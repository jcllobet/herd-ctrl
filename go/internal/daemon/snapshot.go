package daemon

import (
	"bytes"
	"compress/zlib"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/jcllobet/pastor-ai/go/internal/guard"
)

const (
	refPrefix       = "refs/pastor/work/"
	branchPrefix    = "pastor/work/"
	tooLarge        = 5 * 1024 * 1024
	binaryBytes     = 1024 * 1024
	maxName         = 1000
	maxListed       = 100_000
	emptySHA        = "0000000000000000000000000000000000000000"
	emptyTree       = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
	emptyBlob       = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
	gitlink         = "160000"
	pushTimeout     = 60 * time.Second
	gitTimeout      = 60 * time.Second
	checkoutTimeout = 8 * time.Second
	include         = "include"
	withhold        = "withhold"
	skip            = "skip"
	unread          = "unread"
)

var (
	magic = [][]byte{[]byte("\x89PNG\r\n\x1a\n"), []byte("\xff\xd8\xff"), []byte("GIF87a"), []byte("GIF89a"),
		[]byte("\x00\x00\x01\x00"), []byte("wOFF"), []byte("wOF2"), []byte("%PDF-")}
	taskName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$`)
	drive    = regexp.MustCompile(`^[A-Za-z]:`)
	neutral  = []string{"-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
		"-c", "core.quotePath=true", "-c", "protocol.ext.allow=never", "-c", "push.recurseSubmodules=no",
		"-c", "push.gpgSign=false", "-c", "commit.gpgSign=false", "-c", "submodule.recurse=false",
		"-c", "fetch.recurseSubmodules=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
		"--attr-source=" + emptyTree}
	networkEnv = map[string]bool{"GIT_SSH": true, "GIT_SSH_COMMAND": true, "GIT_SSH_VARIANT": true, "GIT_ASKPASS": true,
		"GIT_CONFIG_GLOBAL": true, "GIT_CONFIG_NOSYSTEM": true, "GIT_SSL_NO_VERIFY": true, "GIT_SSL_CAINFO": true,
		"GIT_SSL_CAPATH": true, "GIT_PROXY_COMMAND": true, "GIT_EXEC_PATH": true}
	author = []string{"GIT_AUTHOR_NAME=Pastor", "GIT_AUTHOR_EMAIL=pastor@localhost", "GIT_COMMITTER_NAME=Pastor",
		"GIT_COMMITTER_EMAIL=pastor@localhost"}
)

// Failed is a snapshot that could not be built; its message names only the git command, never a path.
type Failed struct{ Why string }

func (f *Failed) Error() string { return f.Why }

// seen is one path as the daemon read it from the work tree.
type seen struct {
	kind  string
	data  []byte
	mode  string
	links uint64
	size  int64
}

// Verdict decides one path: include it, withhold it with why, or skip it.
type Verdict struct {
	Path, Verdict, Why, Mode string
	Data                     []byte
}

type Withheld struct {
	Path string `json:"path"`
	Why  string `json:"why"`
}

// Saved is one snapshot: its base and commit, and what the record shows of it.
type Saved struct {
	Base, Commit, Tree string
	TakenAtMS          int64
	Files              []M
	Diff               string
	Withheld           []Withheld
	OnMain             []string
	Prints             map[string]string
	Failed             string
}

// Baseline is the checkout as it was at the claim: what differed from base then is the person's, not the task's.
type Baseline struct {
	Base    string            `json:"base"`
	Prints  map[string]string `json:"prints"`
	Ignored []string          `json:"ignored"`
	Blobs   []string          `json:"blobs"`
}

func gitEnv(network bool, extra ...string) []string {
	var env []string
	for _, kv := range os.Environ() {
		name, _, _ := strings.Cut(kv, "=")
		if !strings.HasPrefix(name, "GIT_") || network && networkEnv[name] {
			env = append(env, kv)
		}
	}
	env = append(env, "GIT_OPTIONAL_LOCKS=0", "GIT_TERMINAL_PROMPT=0", "GIT_PAGER=cat", "GIT_ATTR_NOSYSTEM=1")
	if !network {
		env = append(env, "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL="+os.DevNull)
	}
	return append(env, extra...)
}

func verbOf(args []string) string {
	for i := 0; i < len(args); i++ {
		if args[i] == "-c" {
			i++
			continue
		}
		if args[i] != "" && !strings.HasPrefix(args[i], "-") {
			return args[i]
		}
	}
	return "git"
}

type gitRun struct {
	env     []string
	stdin   []byte
	check   bool
	timeout time.Duration
}

type ran struct {
	code           int
	stdout, stderr []byte
}

func runGit(cwd string, o gitRun, args ...string) (*ran, error) {
	verb := verbOf(args)
	if o.timeout == 0 {
		o.timeout = gitTimeout
	}
	if o.env == nil {
		o.env = gitEnv(false)
	}
	ctx, cancel := context.WithTimeout(context.Background(), o.timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "git", append(append([]string{}, neutral...), args...)...)
	cmd.Dir, cmd.Env = cwd, o.env
	if o.stdin != nil {
		cmd.Stdin = bytes.NewReader(o.stdin)
	}
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	err := cmd.Run()
	if ctx.Err() != nil {
		return nil, &Failed{fmt.Sprintf("git %s did not finish in %.0f s", verb, o.timeout.Seconds())}
	}
	code := 0
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		code = exit.ExitCode()
	} else if err != nil {
		return nil, &Failed{fmt.Sprintf("git %s could not run", verb)}
	}
	if o.check && code != 0 {
		return nil, &Failed{fmt.Sprintf("git %s exited %d", verb, code)}
	}
	return &ran{code, out.Bytes(), errOut.Bytes()}, nil
}

func text(r *ran) string { return strings.TrimSpace(string(r.stdout)) }

func paths(raw []byte) []string {
	var out []string
	for _, p := range bytes.Split(raw, []byte{0}) {
		if len(p) > 0 {
			out = append(out, string(p))
		}
	}
	return out
}

// toplevel is the top folder of the work tree around cwd, or "".
func toplevel(cwd string) string {
	r, err := runGit(cwd, gitRun{timeout: 3 * time.Second}, "rev-parse", "--show-toplevel")
	if err != nil || r.code != 0 {
		return ""
	}
	return text(r)
}

// outside is the reference's contract.records.outside: a path a record may not name.
func outside(p string) bool {
	if strings.HasPrefix(p, "/") || strings.HasPrefix(p, "\\") || strings.HasPrefix(p, "~") || drive.MatchString(p) {
		return true
	}
	for _, part := range strings.FieldsFunc(p, func(r rune) bool { return r == '/' || r == '\\' }) {
		if part == ".." {
			return true
		}
	}
	return false
}

// shown is the name a record may carry for path, or "" when it cannot carry it.
func shown(p string) string {
	if !utf8.ValidString(p) || utf8.RuneCountInString(p) > maxName || outside(p) {
		return ""
	}
	return p
}

func standIn(p string) string {
	sum := sha256.Sum256([]byte(p))
	return "unnamed-" + hex.EncodeToString(sum[:])[:16]
}

func shownOr(p string) string {
	if s := shown(p); s != "" {
		return s
	}
	return standIn(p)
}

func blobID(data []byte) string {
	h := sha1.New()
	fmt.Fprintf(h, "blob %d\x00", len(data))
	h.Write(data)
	return hex.EncodeToString(h.Sum(nil))
}

func gone(err error) bool {
	return errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ENOTDIR) || errors.Is(err, syscall.ELOOP)
}

// readPath reads p from the work tree one folder at a time, never following a link: a folder that is a link
// or swapped for one leaves the path absent, a link at the end is read as a link.
func readPath(top *os.Root, p string) seen {
	parts := strings.Split(p, "/")
	at := top
	for _, name := range parts[:len(parts)-1] {
		info, err := at.Lstat(name)
		if err != nil {
			if gone(err) {
				return seen{kind: "absent"}
			}
			return seen{kind: "error"}
		}
		if !info.IsDir() {
			return seen{kind: "absent"}
		}
		next, err := at.OpenRoot(name)
		if err != nil {
			return seen{kind: "absent"}
		}
		defer next.Close()
		opened, err := next.Stat(".")
		if err != nil || !os.SameFile(info, opened) {
			return seen{kind: "absent"}
		}
		at = next
	}
	last := parts[len(parts)-1]
	info, err := at.Lstat(last)
	if err != nil {
		if gone(err) {
			return seen{kind: "absent"}
		}
		return seen{kind: "error"}
	}
	if info.Mode()&fs.ModeSymlink != 0 {
		target, err := at.Readlink(last)
		if err != nil {
			return seen{kind: "error"}
		}
		return seen{kind: "link", data: []byte(target), mode: "120000", size: int64(len(target))}
	}
	if !info.Mode().IsRegular() {
		return seen{kind: "other"}
	}
	f, err := at.OpenFile(last, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return seen{kind: "error"}
	}
	defer f.Close()
	now, err := f.Stat()
	if err != nil || !now.Mode().IsRegular() || !os.SameFile(info, now) {
		return seen{kind: "error"}
	}
	data, err := io.ReadAll(io.LimitReader(f, tooLarge+1))
	if err != nil {
		return seen{kind: "error"}
	}
	mode := "100644"
	if now.Mode()&0o111 != 0 {
		mode = "100755"
	}
	return seen{kind: "file", data: data, mode: mode, links: links(now), size: now.Size()}
}

func latin1(data []byte) string {
	r := make([]rune, len(data))
	for i, b := range data {
		r[i] = rune(b)
	}
	return string(r)
}

func content(clean string, s seen) Verdict {
	if s.size > tooLarge || len(s.data) > tooLarge {
		return Verdict{Path: clean, Verdict: withhold, Why: "too_large"}
	}
	body := ""
	if utf8.Valid(s.data) && !bytes.Contains(s.data, []byte{0}) {
		body = string(s.data)
	} else {
		signed := false
		for _, m := range magic {
			signed = signed || bytes.HasPrefix(s.data, m)
		}
		if len(s.data) > binaryBytes || !signed {
			return Verdict{Path: clean, Verdict: withhold, Why: "binary"}
		}
		body = latin1(s.data)
	}
	if holdsSecret(body) {
		return Verdict{Path: clean, Verdict: withhold, Why: "secret"}
	}
	return Verdict{Path: clean, Verdict: include, Mode: s.mode, Data: s.data}
}

func rule(clean string, s seen) Verdict {
	switch {
	case s.kind == "absent":
		return Verdict{Path: clean, Verdict: include}
	case s.kind == "other" || s.kind == "error":
		return Verdict{Path: clean, Verdict: withhold, Why: "unreadable"}
	case s.kind == "file" && s.links > 1:
		return Verdict{Path: clean, Verdict: withhold, Why: "hard_link"}
	}
	return content(clean, s)
}

func inside(p string) string {
	if filepath.IsAbs(p) {
		return ""
	}
	clean := path.Clean(p)
	if clean == "." || clean == ".." || strings.HasPrefix(clean, "../") || clean == ".git" || strings.HasPrefix(clean, ".git/") {
		return ""
	}
	return clean
}

func neverShared(p string) bool {
	name := p[strings.LastIndex(p, "/")+1:]
	for _, shape := range neverShare {
		if ok, _ := path.Match(shape, name); ok {
			return true
		}
	}
	return false
}

func ruled(top *os.Root, p string) (Verdict, seen) {
	if shown(p) == "" {
		return Verdict{Path: standIn(p), Verdict: withhold, Why: "unreadable"}, seen{kind: "unnamed"}
	}
	if neverShared(p) {
		return Verdict{Path: p, Verdict: withhold, Why: "never_share"}, seen{kind: "never_share"}
	}
	s := readPath(top, p)
	return rule(p, s), s
}

// decide is what the snapshot does with one path: the test's way in to the rules production reaches through
// ruled and look.
func decide(root, p string) Verdict {
	clean := inside(p)
	if clean == "" {
		return Verdict{Path: p, Verdict: skip, Why: "outside"}
	}
	top, err := os.OpenRoot(root)
	if err != nil {
		return Verdict{Path: p, Verdict: withhold, Why: "unreadable"}
	}
	defer top.Close()
	v, _ := ruled(top, clean)
	return v
}

func fingerprint(s seen) string {
	if s.kind == "file" || s.kind == "link" {
		return fmt.Sprintf("%s:%s:%d:%s", s.kind, s.mode, s.size, blobID(s.data))
	}
	return s.kind
}

func printField(p string, i int) string {
	if !strings.HasPrefix(p, "file:") && !strings.HasPrefix(p, "link:") {
		return ""
	}
	fields := strings.Split(p, ":")
	if i >= len(fields) {
		return ""
	}
	return fields[i]
}

func printSize(p string) int {
	n, _ := strconv.Atoi(printField(p, 2))
	return n
}

func same(entry *treeEntry, p string) bool {
	if entry == nil {
		return p == "absent"
	}
	return printField(p, 1) == entry.mode && printField(p, 3) == entry.sha
}

type statKey struct {
	dev, ino           uint64
	mode               uint32
	size, mtime, ctime int64
	nlink              uint64
}

func keyOf(top *os.Root, p string) (statKey, bool) {
	info, err := top.Lstat(p)
	if err != nil {
		return statKey{}, false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return statKey{}, false
	}
	mtime, ctime := stamps(st)
	return statKey{uint64(st.Dev), uint64(st.Ino), uint32(st.Mode), st.Size, mtime, ctime, uint64(st.Nlink)}, true
}

func ignoredPath(p string, ignored map[string]bool) bool {
	if ignored[p] {
		return true
	}
	parts := strings.Split(p, "/")
	for i := 1; i < len(parts); i++ {
		if ignored[strings.Join(parts[:i], "/")+"/"] {
			return true
		}
	}
	return false
}

// Checkout is the person's checkout. The daemon only reads it: rev-parse, symbolic-ref, for-each-ref, rev-list
// and config --get, which read no work tree.
type Checkout struct {
	Root, gitDir, Index, objects, exclude string
}

func newCheckout(root string) (*Checkout, error) {
	r, err := runGit(root, gitRun{check: true, timeout: checkoutTimeout}, "rev-parse", "--path-format=absolute",
		"--git-dir", "--git-common-dir", "--git-path", "index")
	if err != nil {
		return nil, err
	}
	found := strings.Split(text(r), "\n")
	if len(found) != 3 {
		return nil, &Failed{"git rev-parse did not name the checkout's folders"}
	}
	return &Checkout{Root: root, gitDir: found[0], Index: found[2], objects: filepath.Join(found[1], "objects"),
		exclude: filepath.Join(found[1], "info", "exclude")}, nil
}

func (c *Checkout) git(check, network bool, args ...string) (*ran, error) {
	return runGit(c.Root, gitRun{env: gitEnv(network), check: check, timeout: checkoutTimeout},
		append([]string{"--git-dir=" + c.gitDir}, args...)...)
}

func (c *Checkout) head() (string, error) {
	r, err := c.git(true, false, "rev-parse", "--verify", "-q", "HEAD^{commit}")
	if err != nil {
		return "", err
	}
	return text(r), nil
}

func (c *Checkout) tracking() (string, string, error) {
	mine := ""
	if r, err := c.git(false, false, "symbolic-ref", "-q", "HEAD"); err == nil && r.code == 0 {
		mine = text(r)
	}
	args := []string{"for-each-ref", "--format=%(refname)%00%(symref)%00%(upstream)", "refs/remotes/origin/HEAD"}
	if mine != "" {
		args = append(args, mine)
	}
	r, err := c.git(true, false, args...)
	if err != nil {
		return "", "", err
	}
	defaultBranch, upstream := "", ""
	for _, line := range strings.Split(string(r.stdout), "\n") {
		f := append(strings.Split(line, "\x00"), "", "")
		switch {
		case f[0] == "refs/remotes/origin/HEAD" && strings.HasPrefix(f[1], "refs/remotes/origin/"):
			defaultBranch = strings.TrimPrefix(f[1], "refs/remotes/origin/")
		case f[0] == mine && mine != "" && strings.HasPrefix(f[2], "refs/remotes/origin/"):
			upstream = strings.TrimPrefix(f[2], "refs/remotes/origin/")
		}
	}
	return defaultBranch, upstream, nil
}

func (c *Checkout) url(push bool) string {
	names := []string{"remote.origin.url"}
	if push {
		names = []string{"remote.origin.pushurl", "remote.origin.url"}
	}
	u := ""
	for _, name := range names {
		if r, err := c.git(false, false, "config", "--get", name); err == nil {
			if u = text(r); u != "" {
				break
			}
		}
	}
	if u == "" || strings.HasPrefix(u, "-") {
		return ""
	}
	if strings.Contains(u, "://") || scp.MatchString(u) || filepath.IsAbs(u) {
		return u
	}
	return filepath.Clean(filepath.Join(c.Root, u))
}

func regular(p string) bool {
	info, err := os.Stat(p)
	return err == nil && info.Mode().IsRegular()
}

func (c *Checkout) excludes() []string {
	named := ""
	if r, err := c.git(false, true, "config", "--path", "--get", "core.excludesFile"); err == nil {
		named = text(r)
	}
	var out []string
	for _, f := range []string{c.exclude, named} {
		if f != "" && regular(f) {
			out = append(out, f)
		}
	}
	return out
}

// local lists the blobs of every commit, stash and reflog entry the origin does not have: the person's.
func (c *Checkout) local() []string {
	r, err := c.git(false, false, "rev-list", "--objects", "--no-object-names", "--filter=object:type=blob", "--all",
		"--reflog", "--not", "--remotes=origin")
	if err != nil || r.code != 0 {
		return []string{}
	}
	out := strings.Fields(string(r.stdout))
	return out[:min(len(out), maxListed)]
}

type treeEntry struct{ mode, sha string }

// snapStore is the daemon's own bare repository for one checkout, PASTOR_HOME/snapshots/<id>.git. It reads the
// checkout's objects through an alternates file and never writes to the checkout.
type snapStore struct {
	dir           string
	checkout      *Checkout
	defaultBranch string
	trees         map[string]map[string]*treeEntry
	treeOrder     []string
}

func newStore(home string, c *Checkout) (*snapStore, error) {
	sum := sha256.Sum256([]byte(guard.Realpath(c.Root)))
	dir := filepath.Join(home, "snapshots", hex.EncodeToString(sum[:])[:16]+".git")
	s := &snapStore{dir: dir, checkout: c, trees: map[string]map[string]*treeEntry{}}
	if info, err := os.Stat(filepath.Join(dir, "objects")); err != nil || !info.IsDir() {
		if err := os.MkdirAll(filepath.Dir(dir), 0o700); err != nil {
			return nil, err
		}
		if _, err := runGit(filepath.Dir(dir), gitRun{check: true}, "init", "-q", "--bare", "--template=", "--", dir); err != nil {
			return nil, err
		}
	}
	alternates := filepath.Join(dir, "objects", "info", "alternates")
	if err := os.MkdirAll(filepath.Dir(alternates), 0o700); err != nil {
		return nil, err
	}
	if raw, err := os.ReadFile(alternates); err != nil || string(raw) != c.objects+"\n" {
		if err := os.WriteFile(alternates, []byte(c.objects+"\n"), 0o600); err != nil {
			return nil, err
		}
	}
	return s, nil
}

func (s *snapStore) git(o gitRun, args ...string) (*ran, error) {
	return runGit(s.dir, o, append([]string{"--git-dir=" + s.dir}, args...)...)
}

// shadow runs a command that reads the work tree with the store as git-dir and the checkout's index, so the
// checkout's config, attributes, filters and hooks are never read.
func (s *snapStore) shadow(args ...string) (*ran, error) {
	return runGit(s.dir, gitRun{env: gitEnv(false, "GIT_INDEX_FILE="+s.checkout.Index), check: true, timeout: checkoutTimeout},
		append([]string{"-c", "core.bare=false", "--git-dir=" + s.dir, "--work-tree=" + s.checkout.Root}, args...)...)
}

type candidate struct {
	path   string
	nested bool
}

func (s *snapStore) excludeArgs() []string {
	var out []string
	for _, f := range s.checkout.excludes() {
		out = append(out, "--exclude-from="+f)
	}
	return out
}

func (s *snapStore) candidates(base string) ([]candidate, error) {
	r, err := s.shadow("diff-index", "-z", "--raw", "--no-renames", "--ignore-submodules=dirty", base, "--")
	if err != nil {
		return nil, err
	}
	found := map[string]bool{}
	fields := bytes.Split(r.stdout, []byte{0})
	for i := 0; i+1 < len(fields); i += 2 {
		head := fields[i]
		if bytes.HasPrefix(head, []byte(":")) {
			modes := strings.Fields(string(head[1:]))
			found[string(fields[i+1])] = len(modes) >= 2 && (modes[0] == gitlink || modes[1] == gitlink)
		}
	}
	others, err := s.shadow(append(append([]string{"ls-files", "-z", "--others", "--exclude-standard"}, s.excludeArgs()...), "--")...)
	if err != nil {
		return nil, err
	}
	for _, p := range paths(others.stdout) {
		found[strings.TrimRight(p, "/")] = strings.HasSuffix(p, "/")
	}
	out := make([]candidate, 0, len(found))
	for p, nested := range found {
		out = append(out, candidate{p, nested})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].path < out[j].path })
	return out, nil
}

func (s *snapStore) ignored() ([]string, error) {
	r, err := s.shadow(append(append([]string{"ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"},
		s.excludeArgs()...), "--")...)
	if err != nil {
		return nil, err
	}
	out := paths(r.stdout)
	if out == nil {
		out = []string{}
	}
	return out[:min(len(out), maxListed)], nil
}

// blob writes data as a loose object of the store, from the bytes that were scanned.
func (s *snapStore) blob(data []byte) (string, error) {
	sha := blobID(data)
	p := filepath.Join(s.dir, "objects", sha[:2], sha[2:])
	if _, err := os.Stat(p); err == nil {
		return sha, nil
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return "", err
	}
	var packed bytes.Buffer
	z := zlib.NewWriter(&packed)
	fmt.Fprintf(z, "blob %d\x00", len(data))
	z.Write(data)
	z.Close()
	draft, err := os.CreateTemp(filepath.Dir(p), "tmp-")
	if err != nil {
		return "", err
	}
	_, err = draft.Write(packed.Bytes())
	err = errors.Join(err, draft.Close(), os.Chmod(draft.Name(), 0o444))
	if err == nil {
		err = os.Rename(draft.Name(), p)
	}
	if err != nil {
		os.Remove(draft.Name())
		return "", err
	}
	return sha, nil
}

func (s *snapStore) has(sha string) bool {
	r, err := s.git(gitRun{}, "cat-file", "-e", sha+"^{commit}")
	return err == nil && r.code == 0
}

func (s *snapStore) entries(commit string) (map[string]*treeEntry, error) {
	if found, ok := s.trees[commit]; ok {
		return found, nil
	}
	r, err := s.git(gitRun{check: true}, "ls-tree", "-r", "-z", "--full-tree", commit)
	if err != nil {
		return nil, err
	}
	found := map[string]*treeEntry{}
	for _, item := range bytes.Split(r.stdout, []byte{0}) {
		meta, p, ok := bytes.Cut(item, []byte{'\t'})
		if !ok {
			continue
		}
		f := strings.Fields(string(meta))
		if len(f) == 3 {
			found[string(p)] = &treeEntry{f[0], f[2]}
		}
	}
	if len(s.treeOrder) >= 2 {
		delete(s.trees, s.treeOrder[0])
		s.treeOrder = s.treeOrder[1:]
	}
	s.trees[commit], s.treeOrder = found, append(s.treeOrder, commit)
	return found, nil
}

var symref = regexp.MustCompile(`ref: refs/heads/(\S+)\tHEAD`)

// base fetches the origin's branches into the store and returns the merge-base of head with them: always a
// commit the origin has now.
func (s *snapStore) base(head string) (string, error) {
	defaultBranch, upstream, err := s.checkout.tracking()
	if err != nil {
		return "", err
	}
	u := s.checkout.url(false)
	if u == "" {
		return "", &Failed{"the checkout has no origin remote"}
	}
	if defaultBranch != "" {
		s.defaultBranch = defaultBranch
	}
	if s.defaultBranch == "" {
		r, err := s.git(gitRun{env: gitEnv(true), timeout: pushTimeout}, "ls-remote", "--symref", u, "HEAD")
		if err == nil {
			if m := symref.FindStringSubmatch(string(r.stdout)); m != nil {
				s.defaultBranch = m[1]
			}
		}
	}
	if s.defaultBranch == "" {
		return "", &Failed{"the origin's default branch is unknown"}
	}
	branches := []string{s.defaultBranch}
	if upstream != "" && upstream != s.defaultBranch {
		branches = append(branches, upstream)
	}
	for _, b := range branches {
		r, err := s.git(gitRun{env: gitEnv(true), timeout: pushTimeout}, "fetch", "-q", "--no-tags", "--no-write-fetch-head",
			"--no-recurse-submodules", u, "+refs/heads/"+b+":refs/remotes/origin/"+b)
		if (err != nil || r.code != 0) && b == s.defaultBranch {
			return "", &Failed{"the origin cannot be reached to learn what is on it"}
		}
	}
	target := ""
	for _, b := range []string{upstream, s.defaultBranch} {
		if b != "" && s.has("refs/remotes/origin/"+b) {
			target = b
			break
		}
	}
	if target == "" {
		return "", &Failed{"the origin has none of the checkout's branches"}
	}
	r, err := s.git(gitRun{}, "merge-base", head, "refs/remotes/origin/"+target)
	if err != nil || r.code != 0 {
		return "", &Failed{"HEAD shares no commit with origin's " + target}
	}
	return text(r), nil
}

// tree writes base plus the changes as a tree, through a scratch index of the store's: the person's index is
// only ever read. It also names the paths git refused to put in an index.
func (s *snapStore) tree(base string, changes []Verdict, blobs map[string]string) (string, map[string]bool, error) {
	scratch, err := os.MkdirTemp(s.dir, "index-")
	if err != nil {
		return "", nil, err
	}
	defer os.RemoveAll(scratch)
	env := gitEnv(false, "GIT_INDEX_FILE="+filepath.Join(scratch, "index"))
	if _, err := s.git(gitRun{env: env, check: true}, "read-tree", base); err != nil {
		return "", nil, err
	}
	var lines bytes.Buffer
	for _, v := range changes {
		if v.Mode != "" {
			fmt.Fprintf(&lines, "%s %s\t%s\x00", v.Mode, blobs[v.Path], v.Path)
		} else {
			fmt.Fprintf(&lines, "0 %s\t%s\x00", emptySHA, v.Path)
		}
	}
	if lines.Len() > 0 {
		if _, err := s.git(gitRun{env: env, stdin: lines.Bytes(), check: true}, "update-index", "-z", "--index-info"); err != nil {
			return "", nil, err
		}
	}
	listed, err := s.git(gitRun{env: env, check: true}, "ls-files", "-z")
	if err != nil {
		return "", nil, err
	}
	kept := map[string]bool{}
	for _, p := range paths(listed.stdout) {
		kept[p] = true
	}
	refused := map[string]bool{}
	for _, v := range changes {
		if v.Mode != "" && !kept[v.Path] {
			refused[v.Path] = true
		}
	}
	written, err := s.git(gitRun{env: env, check: true}, "write-tree")
	if err != nil {
		return "", nil, err
	}
	return text(written), refused, nil
}

func (s *snapStore) commit(tree, base, task string) (string, error) {
	r, err := s.git(gitRun{env: gitEnv(false, author...), check: true}, "commit-tree", tree, "-p", base, "-m", "pastor work on "+task)
	if err != nil {
		return "", err
	}
	return text(r), nil
}

func (s *snapStore) diff(old, updated string) ([]M, string, error) {
	statuses, err := s.git(gitRun{check: true}, "diff", "--name-status", "-z", "--no-renames", old, updated, "--")
	if err != nil {
		return nil, "", err
	}
	kinds := paths(statuses.stdout)
	change := map[string]string{}
	for i := 0; i+1 < len(kinds); i += 2 {
		change[kinds[i+1]] = kinds[i]
	}
	stats, err := s.git(gitRun{check: true}, "diff", "--numstat", "-z", "--no-renames", old, updated, "--")
	if err != nil {
		return nil, "", err
	}
	files := []M{}
	for _, item := range bytes.Split(stats.stdout, []byte{0}) {
		f := strings.SplitN(string(item), "\t", 3)
		if len(f) != 3 {
			continue
		}
		kind := map[string]string{"A": "added", "D": "deleted"}[change[f[2]]]
		if kind == "" {
			kind = "modified"
		}
		added, _ := strconv.Atoi(f[0])
		removed, _ := strconv.Atoi(f[1])
		files = append(files, M{"path": f[2], "change": kind, "added": added, "removed": removed, "region": nil,
			"binary": f[0] == "-"})
	}
	whole, err := s.git(gitRun{check: true}, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
		"--src-prefix=a/", "--dst-prefix=b/", old, updated, "--")
	if err != nil {
		return nil, "", err
	}
	return files, strings.ToValidUTF8(string(whole.stdout), "�"), nil
}

func (s *snapStore) onMain(since, head string) []string {
	if since == "" || s.defaultBranch == "" {
		return []string{}
	}
	mine, err1 := s.git(gitRun{}, "rev-list", since+".."+head)
	main, err2 := s.git(gitRun{}, "rev-list", since+"..refs/remotes/origin/"+s.defaultBranch)
	if err1 != nil || err2 != nil || mine.code != 0 || main.code != 0 {
		return []string{}
	}
	landed := map[string]bool{}
	for _, c := range strings.Fields(string(main.stdout)) {
		landed[c] = true
	}
	out := []string{}
	for _, c := range strings.Fields(string(mine.stdout)) {
		if landed[c] {
			out = append(out, c)
		}
	}
	return out
}

// push sends the snapshot to refs/pastor/work/<task> on the origin, or to the branch pastor/work/<task> when the
// origin refuses refs outside refs/heads.
func (s *snapStore) push(task, commit string) string {
	u := s.checkout.url(true)
	if u == "" {
		return ""
	}
	for _, target := range []string{refPrefix + task, "refs/heads/" + branchPrefix + task} {
		r, err := s.git(gitRun{env: gitEnv(true), timeout: pushTimeout}, "push", "--porcelain", "--quiet", "--no-verify", u,
			"+"+commit+":"+target)
		if err != nil {
			return ""
		}
		if r.code == 0 {
			return target
		}
		if !bytes.Contains(append(r.stdout, r.stderr...), []byte("[remote rejected]")) {
			return ""
		}
	}
	return ""
}

type cached struct {
	key     statKey
	keyed   bool
	print   string
	verdict Verdict
	blob    string
}

// project is one checkout's snapshot state: its store and what each path held when last read.
type project struct {
	checkout *Checkout
	store    *snapStore
	cache    map[string]cached
}

type budget struct{ reads, bytes int }

func (p *project) look(top *os.Root, path string, b *budget) (cached, []byte) {
	key, keyed := keyOf(top, path)
	if known, ok := p.cache[path]; keyed && ok && known.keyed && known.key == key {
		return known, nil
	}
	if b.reads <= 0 || b.bytes <= 0 {
		return cached{print: unread, verdict: Verdict{Path: path, Verdict: withhold, Why: "too_many"}}, nil
	}
	b.reads--
	v, s := ruled(top, path)
	b.bytes -= len(s.data)
	data := v.Data
	v.Data = nil
	found := cached{key: key, keyed: keyed, print: fingerprint(s), verdict: v}
	if keyed {
		p.cache[path] = found
	}
	return found, data
}

func (p *project) stored(top *os.Root, path string, found cached, data []byte, b *budget) (cached, error) {
	if found.blob != "" || found.verdict.Mode == "" {
		return found, nil
	}
	if data == nil {
		delete(p.cache, path)
		if found, data = p.look(top, path, b); found.verdict.Verdict != include || data == nil {
			return found, nil
		}
	}
	sha, err := p.store.blob(data)
	if err != nil {
		return found, err
	}
	found.blob = sha
	if found.keyed {
		p.cache[path] = found
	}
	return found, nil
}

func (p *project) links(base string) ([]string, error) {
	entries, err := p.store.entries(base)
	if err != nil {
		return nil, err
	}
	var out []string
	for path, e := range entries {
		if e.mode == gitlink {
			out = append(out, path)
		}
	}
	return out, nil
}

// Snapshots builds the snapshots of every checkout the daemon's sessions claim tasks in. Only the work goroutine
// uses it.
type Snapshots struct {
	home     string
	projects map[string]*project
	// maxPaths, maxBytes and maxReads bound one snapshot: files kept, bytes read and files looked at.
	maxPaths, maxBytes, maxReads int
}

func newSnapshots(home string) *Snapshots {
	return &Snapshots{home: home, projects: map[string]*project{},
		maxPaths: 1000, maxBytes: 64 * 1024 * 1024, maxReads: 5000}
}

func (sn *Snapshots) project(root string) (*project, error) {
	if p := sn.projects[root]; p != nil {
		return p, nil
	}
	c, err := newCheckout(root)
	if err != nil {
		return nil, err
	}
	s, err := newStore(sn.home, c)
	if err != nil {
		return nil, err
	}
	p := &project{checkout: c, store: s, cache: map[string]cached{}}
	sn.projects[root] = p
	return p, nil
}

// Baseline reads the checkout at the claim: HEAD, and what then differed from the origin.
func (sn *Snapshots) Baseline(root string) (string, *Baseline, error) {
	p, err := sn.project(root)
	if err != nil {
		return "", nil, err
	}
	head, err := p.checkout.head()
	if err != nil {
		return "", nil, err
	}
	base, err := p.store.base(head)
	if err != nil {
		return "", nil, err
	}
	top, err := os.OpenRoot(root)
	if err != nil {
		return "", nil, err
	}
	defer top.Close()
	found, err := p.store.candidates(base)
	if err != nil {
		return "", nil, err
	}
	b := &budget{sn.maxReads, sn.maxBytes}
	prints := map[string]string{}
	for _, c := range found {
		if c.nested {
			prints[c.path] = "nested"
		} else {
			seen, _ := p.look(top, c.path, b)
			prints[c.path] = seen.print
		}
	}
	ignored, err := p.store.ignored()
	if err != nil {
		return "", nil, err
	}
	return head, &Baseline{Base: base, Prints: prints, Ignored: ignored, Blobs: p.checkout.local()}, nil
}

// Save builds the snapshot of task's work since the claim: base plus every path whose content changed since the
// claim, as the daemon read it, with the person's own changes and anything unsafe withheld by name.
func (sn *Snapshots) Save(root, task string, baseline *Baseline, since string, shared map[string]string) (*Saved, error) {
	if !taskName.MatchString(task) {
		return nil, fmt.Errorf("task %q cannot name a git ref", task)
	}
	taken := time.Now().UnixMilli()
	p, err := sn.project(root)
	if err != nil {
		return nil, err
	}
	head, err := p.checkout.head()
	if err != nil {
		return nil, err
	}
	base, err := p.store.base(head)
	if err != nil {
		return nil, err
	}
	var claimed map[string]*treeEntry
	if base != baseline.Base {
		if claimed, err = p.store.entries(baseline.Base); err != nil {
			return nil, err
		}
	}
	found, err := p.store.candidates(base)
	if err != nil {
		return nil, err
	}
	top, err := os.OpenRoot(root)
	if err != nil {
		return nil, err
	}
	defer top.Close()
	w := sn.walk(p, top, baseline, claimed, shared)
	if err := w.paths(found); err != nil {
		return nil, err
	}
	return w.finish(base, head, since, task, taken)
}

type walker struct {
	p        *project
	top      *os.Root
	theirs   map[string]string
	claimed  map[string]*treeEntry
	shared   map[string]string
	ignored  map[string]bool
	person   map[string]bool
	changes  []Verdict
	blobs    map[string]string
	withheld map[string]string
	prints   map[string]string
	reads    budget
	room     budget
}

func (sn *Snapshots) walk(p *project, top *os.Root, baseline *Baseline, claimed map[string]*treeEntry,
	shared map[string]string) *walker {
	w := &walker{p: p, top: top, theirs: baseline.Prints, claimed: claimed, shared: shared, ignored: map[string]bool{},
		person: map[string]bool{}, blobs: map[string]string{}, withheld: map[string]string{}, prints: map[string]string{},
		reads: budget{sn.maxReads, sn.maxBytes}, room: budget{sn.maxPaths, sn.maxBytes}}
	for _, i := range baseline.Ignored {
		w.ignored[i] = true
	}
	for _, pr := range baseline.Prints {
		if b := printField(pr, 3); b != "" {
			w.person[b] = true
		}
	}
	for _, b := range baseline.Blobs {
		w.person[b] = true
	}
	delete(w.person, emptyBlob)
	return w
}

func (w *walker) paths(found []candidate) error {
	for _, c := range found {
		if err := w.path(c); err != nil {
			return err
		}
	}
	return nil
}

func (w *walker) path(c candidate) error {
	p := c.path
	name := shownOr(p)
	before, known := w.theirs[p]
	switch {
	case c.nested:
		if !known {
			w.withheld[name] = "nested_repo"
		}
		return nil
	case !known && ignoredPath(p, w.ignored):
		w.withheld[name] = "ignored"
		return nil
	case !known && w.room.reads <= 0:
		w.withheld[name] = "too_many"
		return nil
	case before == unread:
		return nil
	}
	now, data := w.p.look(w.top, p, &w.reads)
	if known && (now.print == before || now.print == unread) {
		return nil
	}
	if w.claimed != nil && !known && same(w.claimed[p], now.print) {
		return nil
	}
	w.prints[p] = now.print
	if w.shared != nil && w.shared[p] == now.print {
		return nil
	}
	if known || w.person[printField(now.print, 3)] {
		w.withheld[name] = "before_claim"
		return nil
	}
	w.room.reads--
	size := printSize(now.print)
	switch {
	case now.verdict.Verdict != include:
		w.withheld[name] = why(now.verdict)
	case size > w.room.bytes:
		w.withheld[name] = "too_large"
	default:
		stored, err := w.p.stored(w.top, p, now, data, &w.reads)
		if err != nil {
			return err
		}
		if stored.verdict.Verdict != include {
			w.withheld[name] = why(stored.verdict)
			return nil
		}
		w.room.bytes -= size
		w.changes = append(w.changes, stored.verdict)
		if stored.blob != "" {
			w.blobs[stored.verdict.Path] = stored.blob
		}
	}
	return nil
}

func why(v Verdict) string {
	if v.Why == "" {
		return "unreadable"
	}
	return v.Why
}

func (w *walker) finish(base, head, since, task string, taken int64) (*Saved, error) {
	links, err := w.p.links(base)
	if err != nil {
		return nil, err
	}
	for _, l := range links {
		w.withheld[shownOr(l)] = "nested_repo"
	}
	tree, refused, err := w.p.store.tree(base, w.changes, w.blobs)
	if err != nil {
		return nil, err
	}
	for r := range refused {
		w.withheld[shownOr(r)] = "unreadable"
	}
	saved := &Saved{Base: base, Tree: tree, TakenAtMS: taken, Files: []M{}, Prints: w.prints}
	baseTree, err := w.p.store.git(gitRun{check: true}, "rev-parse", base+"^{tree}")
	if err != nil {
		return nil, err
	}
	if tree != text(baseTree) {
		if saved.Commit, err = w.p.store.commit(tree, base, task); err != nil {
			return nil, err
		}
		if saved.Files, saved.Diff, err = w.p.store.diff(base, saved.Commit); err != nil {
			return nil, err
		}
	}
	names := make([]string, 0, len(w.withheld))
	for n := range w.withheld {
		names = append(names, n)
	}
	sort.Strings(names)
	saved.Withheld = []Withheld{}
	for _, n := range names {
		saved.Withheld = append(saved.Withheld, Withheld{n, w.withheld[n]})
	}
	saved.OnMain = w.p.store.onMain(since, head)
	return saved, nil
}

// Push sends a snapshot commit to the origin and names the ref it landed on, or "".
func (sn *Snapshots) Push(root, task, commit string) string {
	p, err := sn.project(root)
	if err != nil {
		return ""
	}
	return p.store.push(task, commit)
}

// Last is the record's content when no new snapshot could be built: the last snapshot that reached the origin.
func (sn *Snapshots) Last(root string, snap *Snap, failed string) *Saved {
	taken := time.Now().UnixMilli()
	empty := &Saved{TakenAtMS: taken, Files: []M{}, Withheld: []Withheld{}, OnMain: []string{}, Prints: map[string]string{},
		Failed: failed}
	if snap == nil || snap.Commit == "" {
		return empty
	}
	p, err := sn.project(root)
	if err != nil || !p.store.has(snap.Commit) {
		return empty
	}
	r, err := p.store.git(gitRun{check: true}, "rev-parse", snap.Commit+"^")
	if err != nil {
		return empty
	}
	files, diff, err := p.store.diff(text(r), snap.Commit)
	if err != nil {
		return empty
	}
	empty.Base, empty.Files, empty.Diff = text(r), files, diff
	return empty
}

func links(info fs.FileInfo) uint64 {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return uint64(st.Nlink)
	}
	return 1
}
