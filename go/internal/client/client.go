// Package client is the person's and the harness's side of the daemon's local API: the hook commands the harness
// runs, the git pre-push check, and pastor send, status, takeover and suggestions.
package client

import (
	"bufio"
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	// DefaultPort, KeyHeader, PidFile and KeyFile are the local endpoint: where the daemon listens, the header
	// its key goes in, and the two files it keeps in a home. Everything that reaches the daemon, the daemon's own
	// server included, reads them here.
	DefaultPort = 8788
	KeyHeader   = "X-Pastor-Key"
	PidFile     = "daemon.json"
	KeyFile     = "daemon.key"
)

// The hook budget, in the order it has to hold. A Codex turn's Stop hook waits LingerS for a message; the hook
// command gives it a little longer, so the one that gives up first is the daemon and not the harness; and the
// timeout pastor install writes for Codex's own hook is longer still, so Codex cuts off neither. A Claude
// rewake waits WaitS, which is the same number in the daemon, in the hook command and in what install writes.
// Raise one of these and raise the ones above it.
const (
	LingerS     = 30.0
	LingerLimit = 32 * time.Second
	LingerHookS = 35
	WaitS       = 86400.0
	WaitLimit   = 24 * time.Hour
)

// The project lists a person keeps in their home: the projects a closed session may be resumed in, the ones
// that never answer another person's question, and the ones a teammate's task may be taken over for. pastor
// install writes them and the daemon reads them.
const (
	ResumeFile     = "resume.json"
	AnswersOffFile = "answers-off.json"
	TakeoversFile  = "takeovers.json"
)

// KeyPath is where a home keeps the daemon key.
func KeyPath(home string) string { return filepath.Join(home, KeyFile) }

// Port is the port the daemon listens on: the one named, else PASTOR_DAEMON_PORT, else fallback, else
// DefaultPort. It is the only reader of that variable.
func Port(named, fallback int) int {
	if named > 0 {
		return named
	}
	if p, err := strconv.Atoi(os.Getenv("PASTOR_DAEMON_PORT")); err == nil && p > 0 {
		return p
	}
	if fallback > 0 {
		return fallback
	}
	return DefaultPort
}

// RunningPort is the port the daemon running for home listens on; 0 when none does.
func RunningPort(home string) int {
	u, err := url.Parse(Running(home).URL)
	if err != nil {
		return 0
	}
	p, _ := strconv.Atoi(u.Port())
	return p
}

// Record is what a running daemon writes to PASTOR_HOME/daemon.json, for the commands that look for it.
type Record struct {
	Pid   int    `json:"pid"`
	URL   string `json:"url"`
	Owner string `json:"owner"`
}

// Running reads the record of the daemon running for home; its fields are zero when none does.
func Running(home string) Record {
	var r Record
	if raw, err := os.ReadFile(filepath.Join(home, PidFile)); err == nil {
		json.Unmarshal(raw, &r)
	}
	return r
}

// WriteRecord records the running daemon's pid, URL and owner in its home, for pastor status and stop.
func WriteRecord(home, url, owner string) error {
	if err := os.MkdirAll(home, 0o700); err != nil {
		return err
	}
	raw, _ := json.Marshal(Record{os.Getpid(), url, owner})
	return os.WriteFile(filepath.Join(home, PidFile), raw, 0o600)
}

// RemoveRecord drops the record, when it is this process's own.
func RemoveRecord(home string) {
	if Running(home).Pid == os.Getpid() {
		os.Remove(filepath.Join(home, PidFile))
	}
}

// EnsureKey makes the home's daemon key once, mode 0600, and returns it.
func EnsureKey(home string) (string, error) {
	path := KeyPath(home)
	if key := ReadKey(path); key != "" {
		return key, nil
	}
	if err := os.MkdirAll(home, 0o700); err != nil {
		return "", err
	}
	secret := make([]byte, 32)
	rand.Read(secret)
	draft := fmt.Sprintf("%s.%d.%s", path, os.Getpid(), hex.EncodeToString(secret[:4]))
	f, err := os.OpenFile(draft, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return "", err
	}
	fmt.Fprintf(f, "%s: %s\n", KeyHeader, hex.EncodeToString(secret))
	f.Close()
	defer os.Remove(draft)
	if err := os.Link(draft, path); err != nil && !errors.Is(err, os.ErrExist) {
		return "", err
	}
	return ReadKey(path), nil
}

// Home is PASTOR_HOME, or ~/.pastor.
func Home() string {
	if h := os.Getenv("PASTOR_HOME"); h != "" {
		return h
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".pastor")
}

// DaemonURL is where this laptop's daemon answers: the one named, PASTOR_DAEMON_URL, the URL the running
// daemon wrote to PASTOR_HOME/daemon.json, or 127.0.0.1:8788.
func DaemonURL(named string) string {
	if named != "" {
		return strings.TrimRight(named, "/")
	}
	if env := os.Getenv("PASTOR_DAEMON_URL"); env != "" {
		return strings.TrimRight(env, "/")
	}
	if url := Running(Home()).URL; url != "" {
		return url
	}
	return fmt.Sprintf("http://127.0.0.1:%d", DefaultPort)
}

// ReadKey reads a key file written as one "X-Pastor-Key: <hex>" header line, so curl can send it with -H @file.
func ReadKey(path string) string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	name, value, _ := strings.Cut(string(raw), ":")
	if strings.TrimSpace(name) != KeyHeader {
		return ""
	}
	return strings.TrimSpace(value)
}

// errDown is a daemon that did not answer: down, hung past the limit, or not speaking HTTP.
var errDown = errors.New("the daemon did not answer")

// Call sends one request to the daemon. It returns errDown when nothing answered within limit.
func Call(base, method, path string, body []byte, key string, limit time.Duration) (int, []byte, error) {
	var reader io.Reader
	if body != nil {
		reader = bytes.NewReader(body)
	}
	r, err := http.NewRequest(method, base+path, reader)
	if err != nil {
		return 0, nil, errDown
	}
	r.Header.Set("Content-Type", "application/json")
	if key != "" {
		r.Header.Set(KeyHeader, key)
	}
	c := &http.Client{Timeout: limit, Transport: &http.Transport{DisableKeepAlives: true,
		DialContext: (&net.Dialer{Timeout: limit}).DialContext}}
	resp, err := c.Do(r)
	if err != nil {
		return 0, nil, errDown
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return 0, nil, errDown
	}
	return resp.StatusCode, raw, nil
}

// PrePush is the git pre-push hook: it asks the daemon whether the pushed updates may go and prints each
// refusal. A daemon it cannot reach lets the push go unchecked.
func PrePush(daemon, keyFile, remote string, stdin io.Reader, stderr io.Writer) int {
	var updates []map[string]string
	sc := bufio.NewScanner(stdin)
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) == 4 {
			updates = append(updates, map[string]string{"local_ref": f[0], "local_sha": f[1], "remote_ref": f[2], "remote_sha": f[3]})
		}
	}
	if len(updates) == 0 {
		return 0
	}
	root, err := toplevel()
	if err != nil {
		fmt.Fprintf(stderr, "Pastor could not check this push (%v); it goes ahead unchecked.\n", err)
		return 0
	}
	if keyFile == "" {
		keyFile = KeyPath(Home())
	}
	body, _ := json.Marshal(map[string]any{"root": root, "remote": remote, "updates": updates})
	status, raw, err := Call(DaemonURL(daemon), "POST", "/hook/pre-push", body, ReadKey(keyFile), 20*time.Second)
	var answer struct{ Refused []string }
	if err == nil && status >= 300 {
		err = fmt.Errorf("the daemon answered %d", status)
	}
	if err == nil {
		err = json.Unmarshal(raw, &answer)
	}
	if err != nil {
		fmt.Fprintf(stderr, "Pastor could not check this push (%v); it goes ahead unchecked.\n", err)
		return 0
	}
	for _, line := range answer.Refused {
		fmt.Fprintln(stderr, line)
	}
	if len(answer.Refused) > 0 {
		return 1
	}
	return 0
}

func toplevel() (string, error) {
	dir, err := os.Getwd()
	if err != nil {
		return "", err
	}
	for d := dir; ; d = filepath.Dir(d) {
		if _, err := os.Stat(filepath.Join(d, ".git")); err == nil {
			return d, nil
		}
		if filepath.Dir(d) == d {
			return "", errors.New("not inside a git work tree")
		}
	}
}
