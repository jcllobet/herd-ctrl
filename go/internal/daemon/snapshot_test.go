package daemon

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

type snapCase struct {
	t                       *testing.T
	top, origin, root, base string
	snaps                   *Snapshots
}

func newSnapCase(t *testing.T) *snapCase {
	top, _ := filepath.EvalSymlinks(t.TempDir())
	c := &snapCase{t: t, top: top, origin: filepath.Join(top, "origin.git"), root: filepath.Join(top, "work")}
	git(t, top, "init", "-q", "--bare", "-b", "main", c.origin)
	git(t, top, "init", "-q", "-b", "main", c.root)
	git(t, c.root, "config", "user.name", "Test")
	git(t, c.root, "config", "user.email", "test@example.com")
	c.write(map[string]string{"app.py": "a = 1\n", "lib.py": "b = 2\n", "staged.py": "c = 3\n", "unstaged.py": "d = 4\n",
		".gitignore": "*.log\n"})
	git(t, c.root, "add", "-A")
	git(t, c.root, "commit", "-q", "-m", "base")
	git(t, c.root, "remote", "add", "origin", c.origin)
	git(t, c.root, "push", "-q", "origin", "main")
	c.base = git(t, c.root, "rev-parse", "HEAD")
	c.snaps = newSnapshots(filepath.Join(top, "home"))
	return c
}

func (c *snapCase) write(files map[string]string) {
	for p, text := range files {
		write(c.t, filepath.Join(c.root, p), text)
	}
}

func (c *snapCase) person() string {
	var b strings.Builder
	for _, args := range [][]string{{"ls-files", "--others"}, {"ls-files", "-s"}, {"diff", "--cached"}, {"rev-parse", "HEAD"}} {
		b.WriteString(git(c.t, c.root, args...))
	}
	entries, _ := os.ReadDir(c.root)
	for _, e := range entries {
		if raw, err := os.ReadFile(filepath.Join(c.root, e.Name())); err == nil && e.Type().IsRegular() {
			b.WriteString(e.Name() + string(raw))
		}
	}
	return b.String()
}

// stored is every object the origin and the daemon's own store hold, without the alternates to the checkout.
func (c *snapCase) stored() string {
	own := filepath.Join(c.t.TempDir(), "own.git")
	git(c.t, c.top, "init", "-q", "--bare", own)
	os.RemoveAll(filepath.Join(own, "objects"))
	p, err := c.snaps.project(c.root)
	if err != nil {
		c.t.Fatal(err)
	}
	exec.Command("cp", "-R", filepath.Join(p.store.dir, "objects"), filepath.Join(own, "objects")).Run()
	os.Remove(filepath.Join(own, "objects", "info", "alternates"))
	var b strings.Builder
	for _, where := range []string{c.origin, own} {
		cmd := exec.Command("git", "cat-file", "--batch-all-objects", "--batch")
		cmd.Dir = where
		out, _ := cmd.Output()
		b.Write(out)
	}
	return b.String()
}

func (c *snapCase) saveFrom(task string, baseline *Baseline, since string) *Saved {
	c.t.Helper()
	saved, err := c.snaps.Save(c.root, task, baseline, since, nil)
	if err != nil {
		c.t.Fatal(err)
	}
	return saved
}

func changes(saved *Saved) []string {
	var out []string
	for _, f := range saved.Files {
		out = append(out, str(f["path"])+" "+str(f["change"]))
	}
	sort.Strings(out)
	return out
}

func withheldOf(saved *Saved) []string {
	var out []string
	for _, w := range saved.Withheld {
		out = append(out, w.Path+" "+w.Why)
	}
	sort.Strings(out)
	return out
}

func TestASnapshotHoldsTheTasksChangesLeavesThePersonsWorkAloneAndReachesTheOrigin(t *testing.T) {
	c := newSnapCase(t)
	c.write(map[string]string{".env": "API=hidden-env-value\n", "private.txt": "PRIVATE-LOCAL-COMMIT-NOTE\n"})
	git(t, c.root, "add", ".env", "private.txt")
	git(t, c.root, "commit", "-q", "-m", "local, never pushed")
	git(t, c.root, "checkout", "-q", "-b", "wip")
	c.write(map[string]string{"wip.py": "w = 'PERSON-UNPUSHED-BRANCH'\n"})
	git(t, c.root, "add", "wip.py")
	git(t, c.root, "commit", "-q", "-m", "a branch never pushed")
	git(t, c.root, "checkout", "-q", "main")
	c.write(map[string]string{"stashed.py": "s = 'PERSON-STASH'\n"})
	git(t, c.root, "stash", "push", "-q", "-u")
	c.write(map[string]string{"staged.py": "c = 30\n", "unstaged.py": "d = 40\n", "untracked.py": "e = PERSON-UNTRACKED\n",
		"README.md": "PERSON-EDIT-BEFORE-CLAIM\n", "debug.log": "PERSON-IGNORED-LOG\n"})
	git(t, c.root, "add", "staged.py")
	marker := filepath.Join(c.top, "hook-ran")
	f, _ := os.OpenFile(filepath.Join(c.root, ".git", "config"), os.O_APPEND|os.O_WRONLY, 0)
	fmt.Fprintf(f, "[filter \"x=y\"]\n\tclean = \"echo filter >> %s; cat\"\n\tprocess = \"echo filter >> %s\"\n", marker, marker)
	f.Close()
	write(t, filepath.Join(c.root, ".git", "info", "attributes"), "* filter=x=y\n")
	for _, hook := range []string{"pre-push", "post-index-change", "reference-transaction", "pre-commit"} {
		p := filepath.Join(c.root, ".husky", hook)
		write(t, p, fmt.Sprintf("#!/bin/sh\necho %s >> %s\nexit 1\n", hook, marker))
		os.Chmod(p, 0o755)
	}
	git(t, c.root, "config", "core.hooksPath", ".husky")
	git(t, c.origin, "config", "core.hooksPath", os.DevNull)
	write(t, filepath.Join(c.top, "gitconfig"), "[core]\n\thooksPath = "+filepath.Join(c.root, ".husky")+"\n")
	t.Setenv("GIT_CONFIG_GLOBAL", filepath.Join(c.top, "gitconfig"))
	since, baseline, err := c.snaps.Baseline(c.root)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"untracked.py", "README.md", ".env", "private.txt", "staged.py"} {
		os.Chtimes(filepath.Join(c.root, name), time.Unix(1, 0), time.Unix(1, 0))
	}
	c.write(map[string]string{"app.py": "a = 10\n", "new.py": "n = 1\n", "unstaged.py": "d = 41\n", ".gitignore": "",
		"copied.py": "e = PERSON-UNTRACKED\n"})
	os.Remove(filepath.Join(c.root, "lib.py"))
	attributes := filepath.Join(c.root, ".git", "info", "attributes")
	os.Rename(attributes, attributes+".away")
	git(t, c.root, "-c", "core.hooksPath=/dev/null", "stash", "apply", "-q")
	git(t, c.root, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "wip", "--", "wip.py")
	os.Rename(attributes+".away", attributes)
	before := c.person()
	saved := c.saveFrom("t_1", baseline, since)
	landed := c.snaps.Push(c.root, "t_1", saved.Commit)
	os.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	if c.person() != before {
		t.Fatal("the snapshot changed the person's checkout")
	}
	if raw, err := os.ReadFile(marker); err == nil {
		t.Fatalf("a hook or filter ran: %s", raw)
	}
	if saved.Base != c.base || landed != "refs/pastor/work/t_1" {
		t.Fatalf("base %s landed %s", saved.Base, landed)
	}
	if got := changes(saved); !slices.Equal(got, []string{".gitignore modified", "app.py modified", "lib.py deleted", "new.py added"}) {
		t.Fatalf("files %v", got)
	}
	if got := withheldOf(saved); !slices.Equal(got, []string{"copied.py before_claim", "debug.log ignored", "stashed.py before_claim",
		"unstaged.py before_claim", "wip.py before_claim"}) {
		t.Fatalf("withheld %v", got)
	}
	if a, s := git(t, c.origin, "show", saved.Commit+":app.py"), git(t, c.origin, "show", saved.Commit+":staged.py"); a != "a = 10" || s != "c = 3" {
		t.Fatalf("app %q staged %q", a, s)
	}
	if git(t, c.origin, "rev-parse", "refs/pastor/work/t_1") != saved.Commit {
		t.Fatal("the ref is not the snapshot")
	}
	stored := c.stored()
	for _, private := range []string{"hidden-env-value", "PRIVATE-LOCAL-COMMIT-NOTE", "PERSON-UNTRACKED", "PERSON-EDIT-BEFORE-CLAIM",
		"d = 41", "PERSON-UNPUSHED-BRANCH", "PERSON-STASH", "PERSON-IGNORED-LOG"} {
		if strings.Contains(stored, private) {
			t.Errorf("%q left the laptop", private)
		}
	}
}

func TestEachHostilePathIsIncludedWithheldOrSkippedBeforeAByteLeaves(t *testing.T) {
	t.Parallel()
	c := newSnapCase(t)
	outside := filepath.Join(filepath.Dir(c.root), "outside")
	os.MkdirAll(outside, 0o755)
	planted := map[string]string{"aws": "AKIA" + "IOSFODNN7EXAMPLE", "token": "q8ZtL2vX9mPf4RkW7sYbN3cHd6JgE1uA",
		"key": "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2", "outside": "TEXT-FROM-OUTSIDE-THE-REPO",
		"late": "ghp_" + "Zx9Yw8Vu7Ts6Rq5Po4Nm3Lk2Ji1Hg0FeDcBa", "netrc": "netrc-pass-Q7w",
		"url": "url-pass-R4t", "glpat": "glpat-" + "Ab12Cd34Ef56Gh78Ij90", "slack": "T0001/B0002/XyZ123abc",
		"pem": "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "npm": "npm_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"}
	write(t, filepath.Join(outside, "notes.txt"), planted["outside"])
	c.write(map[string]string{".gitattributes": "*.cfg -diff\n"})
	git(t, c.root, "add", ".gitattributes")
	git(t, c.root, "commit", "-q", "-m", "attributes")
	since, baseline, err := c.snaps.Baseline(c.root)
	if err != nil {
		t.Fatal(err)
	}
	os.Symlink(filepath.Join(outside, "notes.txt"), filepath.Join(c.root, "beta.py"))
	os.Symlink(outside, filepath.Join(c.root, "linkdir"))
	os.Link(filepath.Join(outside, "notes.txt"), filepath.Join(c.root, "linked.txt"))
	syscall.Mkfifo(filepath.Join(c.root, "pipe"), 0o644)
	os.MkdirAll(filepath.Join(c.root, "nested", "inner"), 0o755)
	os.MkdirAll(filepath.Join(c.root, "d", ".git "), 0o755)
	git(t, filepath.Join(c.root, "nested"), "init", "-q")
	var late strings.Builder
	for i := 0; i < 400; i++ {
		fmt.Fprintf(&late, "line_%d = %d\n", i, i)
	}
	c.write(map[string]string{"app.cfg": `api_key = "` + planted["key"] + "\"\n", "nul.py": "x = 1\x00\npassword = 'Zq8LmN2pR7vX4kT9'\n",
		"latin.txt": "caf\xe9\n", "logo.png": "\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "blob.bin": "\x00\x01\x02\x03",
		"cloud.py": "aws = '" + planted["aws"] + "'\n", "settings.py": `session_token = "` + planted["token"] + "\"\n",
		".env": "API=" + planted["token"] + "\n", "id_rsa": "key material\n",
		".netrc":     "machine example.com\nlogin me\npassword " + planted["netrc"] + "\n",
		"deploy.sh":  "git clone https://me:" + planted["url"] + "@example.com/r.git\n",
		"gitlab.txt": planted["glpat"] + "\n", "slack.txt": "https://hooks.slack.com/services/" + planted["slack"] + "\n",
		"key.txt": "-----BEGIN PRIVATE KEY-----\n" + planted["pem"] + "\n", "npm.txt": planted["npm"] + "\n",
		"late.py": late.String() + "token = '" + planted["late"] + "'\n",
		"big.txt": strings.Repeat("x", 5*1024*1024+1), "debug.log": planted["token"], "ok.py": "ok = 1\n",
		`"x`: "quote = 1\n", `"app.py"`: "quoted = 1\n", "new\nline.py": "newline = 1\n",
		"~notes.txt": "tilde = 1\n", "nested/inner/edit.py": "inside = 1\n",
		"report.pdf": "%PDF-1.4\n%\xe2\xe3\n" + planted["aws"] + "\n",
		"slow.txt":   strings.Repeat("key", 100_000) + " " + strings.Repeat("a.", 100_000), "d/.git /x.txt": "dotgit = 1\n"})
	table := map[string][2]string{"ok.py": {"include", ""}, "beta.py": {"include", ""}, "linkdir": {"include", ""},
		"logo.png": {"include", ""}, `"x`: {"include", ""}, `"app.py"`: {"include", ""}, "new\nline.py": {"include", ""},
		"linkdir/notes.txt": {"include", ""}, "../outside/notes.txt": {"skip", "outside"}, ".git/config": {"skip", "outside"},
		"pipe": {"withhold", "unreadable"}, "linked.txt": {"withhold", "hard_link"}, "~notes.txt": {"withhold", "unreadable"},
		"app.cfg": {"withhold", "secret"}, "cloud.py": {"withhold", "secret"}, "settings.py": {"withhold", "secret"},
		"late.py": {"withhold", "secret"}, "deploy.sh": {"withhold", "secret"}, "gitlab.txt": {"withhold", "secret"},
		"slack.txt": {"withhold", "secret"}, "key.txt": {"withhold", "secret"}, "npm.txt": {"withhold", "secret"},
		"nul.py": {"withhold", "binary"}, "latin.txt": {"withhold", "binary"}, "blob.bin": {"withhold", "binary"},
		".env": {"withhold", "never_share"}, "id_rsa": {"withhold", "never_share"}, ".netrc": {"withhold", "never_share"},
		"big.txt": {"withhold", "too_large"}, "report.pdf": {"withhold", "secret"}, "slow.txt": {"include", ""}}
	for p, want := range table {
		began := time.Now()
		v := decide(c.root, p)
		if v.Verdict != want[0] || v.Why != want[1] {
			t.Errorf("%q: %s %s, want %v", p, v.Verdict, v.Why, want)
		}
		// slow.txt is 600 KB of what the secret patterns look for. A pattern that backtracks on it takes
		// minutes, so the bound is only about that, not about how busy the machine is.
		if took := time.Since(began); took > 30*time.Second {
			t.Errorf("%q took %v", p, took)
		}
		if strings.Contains(string(v.Data), planted["outside"]) {
			t.Errorf("%q read outside the repository", p)
		}
	}
	t.Run("a folder swapped for a link while it is read", func(t *testing.T) {
		c.write(map[string]string{"swap/f.txt": "swap = 1\n"})
		stop := make(chan struct{})
		var wg sync.WaitGroup
		wg.Add(1)
		go func() {
			defer wg.Done()
			swap := filepath.Join(c.root, "swap")
			for {
				select {
				case <-stop:
					return
				default:
				}
				os.Rename(swap, swap+".real")
				os.Symlink(outside, swap)
				os.Remove(swap)
				os.Rename(swap+".real", swap)
			}
		}()
		for i := 0; i < 3000; i++ {
			v := decide(c.root, "swap/f.txt")
			if v.Verdict != include || v.Data != nil && string(v.Data) != "swap = 1\n" {
				close(stop)
				wg.Wait()
				t.Fatalf("read %s %q", v.Verdict, v.Data)
			}
		}
		close(stop)
		wg.Wait()
	})
	saved := c.saveFrom("t_2", baseline, since)
	if landed := c.snaps.Push(c.root, "t_2", saved.Commit); landed != "refs/pastor/work/t_2" {
		t.Fatalf("landed %q", landed)
	}
	var files []string
	for _, f := range saved.Files {
		files = append(files, str(f["path"]))
	}
	sort.Strings(files)
	want := []string{`"app.py"`, `"x`, "beta.py", "linkdir", "logo.png", "new\nline.py", "ok.py", "slow.txt", "swap/f.txt"}
	sort.Strings(want)
	if !slices.Equal(files, want) {
		t.Fatalf("files %q", files)
	}
	if a, q := git(t, c.origin, "show", saved.Commit+":app.py"), git(t, c.origin, "show", saved.Commit+`:"app.py"`); a != "a = 1" || q != "quoted = 1" {
		t.Fatalf("app %q quoted %q", a, q)
	}
	var expected []string
	for p, want := range table {
		if want[0] == "withhold" && p != "pipe" {
			name := p
			if strings.HasPrefix(p, "~") {
				// A name Pastor cannot show as it is, such as one that could be read as a home folder, is
				// withheld under a stand-in.
				name = standIn(p)
			}
			expected = append(expected, name+" "+want[1])
		}
	}
	expected = append(expected, "nested nested_repo", "d/.git /x.txt unreadable")
	sort.Strings(expected)
	if got := withheldOf(saved); !slices.Equal(got, expected) {
		t.Fatalf("withheld\n%q\nwant\n%q", got, expected)
	}
	made, err := workRecord(saved, recordFields{Task: "t_2", Repo: "github.com/x/y", Seq: 1, Kind: "paused", Agent: "jesus",
		Harness: "claude-code", Note: "half done", Reason: "usage_limit"})
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(made)
	everything := c.stored() + saved.Diff + string(raw)
	for _, value := range append(values(planted), "Zq8LmN2pR7vX4kT9", "key material", "inside = 1") {
		if strings.Contains(everything, value) {
			t.Errorf("%q left the laptop", value)
		}
	}
	crowded := *saved
	crowded.Files, crowded.Withheld = nil, nil
	for i := 0; i < 200; i++ {
		file := M{}
		for k, v := range saved.Files[0] {
			file[k] = v
		}
		file["path"] = fmt.Sprintf("%s/%d.py", strings.Repeat("d", 900), i)
		crowded.Files = append(crowded.Files, file)
		crowded.Withheld = append(crowded.Withheld, Withheld{fmt.Sprintf("%s/%d.py", strings.Repeat("w", 900), i), "secret"})
	}
	made, err = workRecord(&crowded, recordFields{Task: "t_2", Repo: "github.com/x/y", Seq: 1, Kind: "paused", Agent: "jesus",
		Harness: "claude-code", Note: strings.Repeat("n", 4000), Reason: "usage_limit"})
	if err != nil || recordBytes(made) > recordLimit {
		t.Fatalf("crowded record %d bytes: %v", recordBytes(made), err)
	}
}

func values(m map[string]string) []string {
	var out []string
	for _, v := range m {
		out = append(out, v)
	}
	return out
}

func TestASnapshotIsBuiltOnWhatTheOriginHasNow(t *testing.T) {
	t.Parallel()
	c := newSnapCase(t)
	c.write(map[string]string{"data.txt": "PURGED-FROM-ORIGIN\n"})
	git(t, c.root, "add", "data.txt")
	git(t, c.root, "commit", "-q", "-m", "a commit the origin later drops")
	git(t, c.root, "push", "-q", "origin", "main")
	since, baseline, err := c.snaps.Baseline(c.root)
	if err != nil {
		t.Fatal(err)
	}
	git(t, c.origin, "update-ref", "refs/heads/main", c.base)
	git(t, c.origin, "reflog", "expire", "--expire=now", "--all")
	git(t, c.origin, "gc", "-q", "--prune=now")
	c.write(map[string]string{"app.py": "a = 13\n"})
	saved := c.saveFrom("t_5", baseline, since)
	if landed := c.snaps.Push(c.root, "t_5", saved.Commit); landed != "refs/pastor/work/t_5" {
		t.Fatalf("landed %q", landed)
	}
	if saved.Base != c.base || !slices.Equal(changes(saved), []string{"app.py modified"}) {
		t.Fatalf("base %s files %v", saved.Base, changes(saved))
	}
	if strings.Contains(c.stored(), "PURGED-FROM-ORIGIN") {
		t.Fatal("the purged commit left the laptop")
	}
}

func TestMoreChangedFilesThanASnapshotHoldsAreWithheldByNameWithoutBeingRead(t *testing.T) {
	t.Parallel()
	c := newSnapCase(t)
	for i := 0; i < 4; i++ {
		c.write(map[string]string{fmt.Sprintf("mine_%d.txt", i): fmt.Sprintf("PERSON-UNREAD-%d\n", i)})
	}
	reads := c.snaps.maxReads
	c.snaps.maxReads = 2
	since, baseline, err := c.snaps.Baseline(c.root)
	c.snaps.maxReads = reads
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 5; i++ {
		c.write(map[string]string{fmt.Sprintf("gen_%d.py", i): fmt.Sprintf("generated = %d\n", i)})
	}
	paths := c.snaps.maxPaths
	c.snaps.maxPaths = 3
	saved := c.saveFrom("t_4", baseline, since)
	c.snaps.maxPaths = paths
	var files []string
	for _, f := range saved.Files {
		files = append(files, str(f["path"]))
	}
	if !slices.Equal(files, []string{"gen_0.py", "gen_1.py", "gen_2.py"}) ||
		!slices.Equal(withheldOf(saved), []string{"gen_3.py too_many", "gen_4.py too_many"}) {
		t.Fatalf("files %v withheld %v", files, withheldOf(saved))
	}
	if strings.Contains(c.stored(), "generated = 4") {
		t.Fatal("an unread file left the laptop")
	}
}

func TestAPushTheOriginRefusesUnderRefsPastorLandsOnABranch(t *testing.T) {
	t.Parallel()
	c := newSnapCase(t)
	hook := filepath.Join(c.origin, "hooks", "pre-receive")
	write(t, hook, "#!/bin/sh\nif grep -q ' refs/pastor/'; then exit 1; fi\n")
	os.Chmod(hook, 0o755)
	since, baseline, err := c.snaps.Baseline(c.root)
	if err != nil {
		t.Fatal(err)
	}
	c.write(map[string]string{"app.py": "a = 12\n"})
	saved := c.saveFrom("t_3", baseline, since)
	if landed := c.snaps.Push(c.root, "t_3", saved.Commit); landed != "refs/heads/pastor/work/t_3" {
		t.Fatalf("landed %q", landed)
	}
	if git(t, c.origin, "rev-parse", "refs/heads/pastor/work/t_3") != saved.Commit || git(t, c.origin, "for-each-ref", "refs/pastor") != "" {
		t.Fatal("the branch is not the snapshot")
	}
}

func TestFirstHunksKeepsTheFirstHunkOfEachFileWithinTheBudget(t *testing.T) {
	t.Parallel()
	diff := "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n-c\n+d\ndiff --git a/y b/y\n@@ -1 +1 @@\n-e\n+f\n"
	if got := firstHunks(diff, 1000); got != "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b\ndiff --git a/y b/y\n@@ -1 +1 @@\n-e\n+f\n" {
		t.Fatalf("%q", got)
	}
	if got := firstHunks(diff, 25); got != "diff --git a/x b/x\n" {
		t.Fatalf("%q", got)
	}
}
