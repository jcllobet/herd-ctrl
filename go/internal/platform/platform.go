// Package platform holds what every part of Pastor shares: errors, the clock, ids and the log.
package platform

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"math"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Error is a refusal the hub sends as {"error", "message", "hint"}.
type Error struct {
	Code    string `json:"error"`
	Message string `json:"message"`
	Hint    string `json:"hint"`
}

func (e *Error) Error() string { return e.Code + ": " + e.Message }

func Errorf(code, hint, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...), Hint: hint}
}

// Status maps an error code to its HTTP status, as in the reference.
var Status = map[string]int{
	"invalid_input": 400, "unauthorized": 401, "forbidden": 403, "not_found": 404,
	"claim_lost": 409, "task_moved": 409, "task_claimed": 409, "record_required": 409,
	"act_not_allowed": 409, "invalid_state": 409,
	"internal_error": 500, "not_built": 501, "database_error": 503,
}

var fake atomic.Pointer[int64]

func NowMS() int64 {
	if f := fake.Load(); f != nil {
		return atomic.LoadInt64(f)
	}
	return time.Now().UnixMilli()
}

// FakeClock pins NowMS for tests. Advance moves it; Stop restores the real clock.
type FakeClock struct{ ms *int64 }

func SetFakeClock(ms int64) FakeClock {
	v := ms
	fake.Store(&v)
	return FakeClock{&v}
}
func (c FakeClock) Advance(ms int64) { atomic.AddInt64(c.ms, ms) }
func (c FakeClock) Stop()            { fake.Store(nil) }

const crockford = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

var (
	idMu   sync.Mutex
	lastHi uint64 // 48-bit ms
	lastLo uint64 // 80-bit random, kept in 64+16 bits
	lastLx uint16
)

// NewID returns a ULID that sorts after every id this process made before, and after `after` when given.
func NewID(prefix string, after ...string) string {
	idMu.Lock()
	defer idMu.Unlock()
	ms := uint64(NowMS())
	var b [10]byte
	_, _ = rand.Read(b[:])
	hi, lo, lx := ms, binary.BigEndian.Uint64(b[:8]), binary.BigEndian.Uint16(b[8:])
	floorHi, floorLo, floorLx := lastHi, lastLo, lastLx
	for _, a := range after {
		if h, l, x, ok := decode(a); ok && less(floorHi, floorLo, floorLx, h, l, x) {
			floorHi, floorLo, floorLx = h, l, x
		}
	}
	if !less(floorHi, floorLo, floorLx, hi, lo, lx) {
		hi, lo, lx = floorHi, floorLo, floorLx+1
		if lx == 0 {
			lo++
			if lo == 0 {
				hi++
			}
		}
	}
	lastHi, lastLo, lastLx = hi, lo, lx
	return prefix + encode(hi, lo, lx)
}

func less(h1, l1 uint64, x1 uint16, h2, l2 uint64, x2 uint16) bool {
	if h1 != h2 {
		return h1 < h2
	}
	if l1 != l2 {
		return l1 < l2
	}
	return x1 < x2
}

func encode(hi, lo uint64, lx uint16) string {
	// 128 bits: 48 time + 80 random, as 26 base32 characters (first holds 3 bits).
	var bits [16]byte
	for i := 0; i < 6; i++ {
		bits[i] = byte(hi >> (40 - 8*i))
	}
	binary.BigEndian.PutUint64(bits[6:14], lo)
	binary.BigEndian.PutUint16(bits[14:], lx)
	out := make([]byte, 26)
	var acc uint32
	n := 2 // 130 bits of output for 128 bits of input: pad two zero bits in front
	idx := 0
	for _, by := range bits {
		acc = acc<<8 | uint32(by)
		n += 8
		for n >= 5 {
			n -= 5
			out[idx] = crockford[(acc>>uint(n))&31]
			idx++
		}
	}
	return string(out)
}

var ulid = regexp.MustCompile(`^[0-9A-HJKMNP-TV-Z]{26}$`)

func decode(s string) (uint64, uint64, uint16, bool) {
	if i := len(s) - 26; i > 0 {
		s = s[i:]
	}
	if !ulid.MatchString(s) {
		return 0, 0, 0, false
	}
	var acc uint64
	var bits [16]byte
	n, idx := -2, 0
	for i := 0; i < 26; i++ {
		v := uint64(indexOf(s[i]))
		acc = acc<<5 | v
		n += 5
		if n >= 8 {
			n -= 8
			bits[idx] = byte(acc >> uint(n))
			idx++
		}
	}
	var hi uint64
	for i := 0; i < 6; i++ {
		hi = hi<<8 | uint64(bits[i])
	}
	return hi, binary.BigEndian.Uint64(bits[6:14]), binary.BigEndian.Uint16(bits[14:]), true
}

func indexOf(c byte) int {
	for i := 0; i < 32; i++ {
		if crockford[i] == c {
			return i
		}
	}
	return 0
}

// IsULID reports whether s is a bare ULID, as an event cursor must be.
func IsULID(s string) bool { return ulid.MatchString(s) }

var logOff = sync.OnceValue(func() bool { return os.Getenv("PASTOR_LOG") == "off" })

// Log writes one JSON line to stderr unless PASTOR_LOG=off when the process first logs.
func Log(event string, fields ...any) {
	if logOff() {
		return
	}
	m := map[string]any{"at_ms": NowMS(), "event": event}
	for i := 0; i+1 < len(fields); i += 2 {
		m[fmt.Sprint(fields[i])] = fields[i+1]
	}
	b, _ := json.Marshal(m)
	os.Stderr.Write(append(b, '\n'))
}

var ownerName = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,31}$`)

// ValidOwner is a login: lowercase letters, digits, - or _, at most 32 long, and never "hub".
func ValidOwner(s string) bool { return s != "hub" && ownerName.MatchString(s) }

func Deref[T any](p *T) T {
	if p == nil {
		var zero T
		return zero
	}
	return *p
}

// Truncate keeps the first n runes of s.
func Truncate(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n])
	}
	return s
}

// Shorten keeps s within n runes, ending a cut one with "...".
func Shorten(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n-3]) + "..."
	}
	return s
}

func SHA256(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

// Marshal is json.Marshal without HTML escaping, as the reference's json.dumps writes.
func Marshal(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimRight(buf.Bytes(), "\n"), nil
}

// WriteFile replaces path through a temporary file beside it, so a reader of path never sees half a write and
// a crash leaves the file as it was.
func WriteFile(path string, raw []byte, mode fs.FileMode) error {
	draft := fmt.Sprintf("%s.%d.tmp", path, os.Getpid())
	if err := os.WriteFile(draft, raw, mode); err != nil {
		return err
	}
	if err := os.Chmod(draft, mode); err != nil {
		os.Remove(draft)
		return err
	}
	if err := os.Rename(draft, path); err != nil {
		os.Remove(draft)
		return err
	}
	return nil
}

var badEnv sync.Map

// Seconds is the duration a variable sets in seconds (0 or more), as milliseconds. Unset, or set to
// anything else, it is fallback; a bad value is logged once.
func Seconds(name string, fallback float64) int64 {
	return int64(envNumber(name, fallback, func(v float64) bool { return v >= 0 }) * 1000)
}

// Number is the number of 0 or more a variable sets, falling back as Seconds does.
func Number(name string, fallback float64) float64 {
	return envNumber(name, fallback, func(v float64) bool { return v >= 0 })
}

// Count is the whole number of at least 1 a variable sets, falling back as Seconds does.
func Count(name string, fallback int) int {
	return int(envNumber(name, float64(fallback), func(v float64) bool { return v >= 1 && v == math.Trunc(v) }))
}

func envNumber(name string, fallback float64, valid func(float64) bool) float64 {
	text := strings.TrimSpace(os.Getenv(name))
	if text == "" {
		return fallback
	}
	if v, err := strconv.ParseFloat(text, 64); err == nil && !math.IsInf(v, 0) && !math.IsNaN(v) && valid(v) {
		return v
	}
	if _, logged := badEnv.LoadOrStore(name+"="+text, true); !logged {
		Log("env.ignored", "name", name, "value", text, "default", fallback)
	}
	return fallback
}
