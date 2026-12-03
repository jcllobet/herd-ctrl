// Package guard is the laptop's edit guard: which regions of which files an edit tool call changes, read before
// the edit runs, and the git questions the daemon asks about them (is this region's change on origin/main yet,
// which regions a push changes).
package guard

import (
	"bytes"
	"context"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/regions"
)

const (
	gitTimeout = 5 * time.Second
	unpushed   = 50
)

// Wanted maps a file, from the repository's top folder, to the regions an edit changes in it.
type Wanted map[string][]string

// ReadText reads a file as text; nil when it does not exist or is a folder.
func ReadText(path string) (*string, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.EISDIR) || errors.Is(err, syscall.ENOTDIR) {
			return nil, nil
		}
		return nil, err
	}
	s := string(raw)
	return &s, nil
}

// Realpath is Python's os.path.realpath: symlinks resolved as far as the path exists, the rest kept.
func Realpath(path string) string {
	path, _ = filepath.Abs(path)
	if real, err := filepath.EvalSymlinks(path); err == nil {
		return real
	}
	parent, base := filepath.Split(path)
	parent = filepath.Clean(parent)
	if parent == path || base == "" {
		return path
	}
	return filepath.Join(Realpath(parent), base)
}

func onDisk(top string, parts []string) string {
	here, found := top, make([]string, 0, len(parts))
	for _, part := range parts {
		entries, _ := os.ReadDir(here)
		present := false
		var folded []string
		for _, e := range entries {
			if e.Name() == part {
				present = true
			}
			if strings.EqualFold(e.Name(), part) {
				folded = append(folded, e.Name())
			}
		}
		if !present && len(folded) == 1 {
			part = folded[0]
		}
		found = append(found, part)
		here = filepath.Join(here, part)
	}
	return strings.Join(found, "/")
}

// projectFile names path, relative to cwd, from the top folder of root, spelled as the disk spells it; "" when it
// is outside root.
func projectFile(path, root, cwd string) string {
	top := Realpath(root)
	target := path
	if !filepath.IsAbs(target) {
		target = filepath.Join(cwd, path)
	}
	rel, err := filepath.Rel(top, Realpath(target))
	if err != nil || rel == "." || strings.HasPrefix(rel, "..") {
		return ""
	}
	return onDisk(top, strings.Split(rel, string(filepath.Separator)))
}

func IsEdit(tool string) bool {
	_, ok := Apply[tool]
	return ok
}

// EditRegions lists the regions an edit tool call would change, by file. An edit Pastor cannot replay on the
// file as it is claims the whole file, when the file exists.
func EditRegions(tool string, input map[string]any, root, cwd string) (Wanted, error) {
	apply := Apply[tool]
	if apply == nil || input == nil {
		return Wanted{}, nil
	}
	at := func(path string) (*string, error) {
		if !filepath.IsAbs(path) {
			path = filepath.Join(cwd, path)
		}
		return ReadText(filepath.Clean(path))
	}
	changes, err := apply(input, at)
	if errors.Is(err, errNotApplied) {
		return wholeFile(input, root, cwd, at)
	}
	if err != nil {
		return nil, err
	}
	wanted := Wanted{}
	for _, c := range changes {
		file := projectFile(c.Path, root, cwd)
		if file == "" {
			continue
		}
		if found := regions.Regions(file, c.Before, c.After); len(found) > 0 {
			wanted[file] = union(wanted[file], found)
		}
	}
	return wanted, nil
}

func wholeFile(input map[string]any, root, cwd string, read ReadFile) (Wanted, error) {
	named, _ := input["file_path"].(string)
	if named == "" {
		named, _ = input["notebook_path"].(string)
	}
	if named == "" {
		return Wanted{}, nil
	}
	file := projectFile(named, root, cwd)
	if file == "" {
		return Wanted{}, nil
	}
	if found, err := read(named); err != nil || found == nil {
		return Wanted{}, err
	}
	return Wanted{file: {regions.WholeFile}}, nil
}

func union(a, b []string) []string {
	seen := map[string]bool{}
	for _, x := range append(append([]string{}, a...), b...) {
		seen[x] = true
	}
	out := make([]string, 0, len(seen))
	for x := range seen {
		out = append(out, x)
	}
	sort.Strings(out)
	return out
}

// Git runs one git command in root and returns its output, or ok false when it fails.
func Git(root string, args ...string) (string, bool) {
	return gitInput(root, nil, args...)
}

func gitInput(root string, stdin []byte, args ...string) (string, bool) {
	ctx, cancel := context.WithTimeout(context.Background(), gitTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", root}, args...)...)
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	out, err := cmd.Output()
	if err != nil {
		return "", false
	}
	return string(out), true
}

// Main is origin's default branch as this checkout knows it and the commit it names, both "" when the checkout
// has no origin. It reads the ref store, so asking on every tick starts no git process.
func Main(root string) (ref, tip string) {
	for _, name := range []string{"refs/remotes/origin/HEAD", "refs/remotes/origin/main"} {
		if tip := Resolve(root, name); tip != "" {
			return name, tip
		}
	}
	return "", ""
}

// behind names a commit on origin/main that changes files and that HEAD does not have yet: one of the commits
// the hub said landed a region of them, else any newer commit on main that touches them.
func behind(root string, files []string, landed map[string][]string) string {
	files = union(nil, files)
	var commits []string
	for _, f := range files {
		commits = append(commits, landed[f]...)
	}
	commits = union(nil, commits)
	if len(commits) > 0 {
		out, ok := Git(root, append(append([]string{"rev-list", "--max-count=1"}, commits...), "^HEAD")...)
		if !ok || strings.TrimSpace(out) != "" {
			if out = strings.TrimSpace(out); out != "" {
				return out
			}
			return commits[0]
		}
	}
	ref, _ := Main(root)
	if ref == "" {
		return ""
	}
	newer, _ := Git(root, append([]string{"rev-list", "--max-count=1", "HEAD.." + ref, "--"}, files...)...)
	return strings.TrimSpace(newer)
}

// at reads file as it is in commit; nil when it is not there.
func at(root, commit, file string) *string {
	out, ok := Git(root, "show", commit+":"+file)
	if !ok {
		return nil
	}
	return &out
}

func blobs(root string, ids []string) map[string]string {
	found := map[string]string{}
	if len(ids) == 0 {
		return found
	}
	out, ok := gitInput(root, []byte(strings.Join(ids, "\n")+"\n"), "cat-file", "--batch")
	if !ok {
		return found
	}
	raw := []byte(out)
	at := 0
	for _, id := range ids {
		nl := bytes.IndexByte(raw[at:], '\n')
		if nl < 0 {
			return map[string]string{}
		}
		head := strings.Fields(string(raw[at : at+nl]))
		if len(head) < 3 {
			return map[string]string{}
		}
		size, err := strconv.Atoi(head[2])
		start := at + nl + 1
		if err != nil || start+size > len(raw) {
			return map[string]string{}
		}
		found[id] = string(raw[start : start+size])
		at = start + size + 1
	}
	return found
}

// Pushed lists the regions a push changes from there (origin's tip; "" for a new branch) to tip, by file; ok
// false when git cannot tell.
func Pushed(root, there, tip string) (Wanted, bool) {
	if there == "" {
		listed, ok := Git(root, "ls-tree", "-r", "-z", "--name-only", tip)
		if !ok {
			return nil, false
		}
		out := Wanted{}
		for _, p := range strings.Split(listed, "\x00") {
			if p != "" {
				out[p] = []string{regions.WholeFile}
			}
		}
		return out, true
	}
	listed, ok := Git(root, "diff-tree", "-r", "-z", "--no-renames", there, tip)
	if !ok {
		return nil, false
	}
	type change struct{ path, a, b, how string }
	var changes []change
	parts := strings.Split(listed, "\x00")
	for i := 0; i+1 < len(parts); i += 2 {
		meta := strings.Fields(parts[i])
		if len(meta) >= 5 {
			changes = append(changes, change{parts[i+1], meta[2], meta[3], meta[4]})
		}
	}
	var ids []string
	for _, c := range changes {
		if c.how == "M" && regions.Splits(c.path) {
			ids = append(ids, c.a, c.b)
		}
	}
	texts := blobs(root, ids)
	out := Wanted{}
	for _, c := range changes {
		a, okA := texts[c.a]
		b, okB := texts[c.b]
		if okA && okB {
			out[c.path] = regions.Regions(c.path, &a, &b)
		} else {
			out[c.path] = []string{regions.WholeFile}
		}
	}
	return out, true
}

// ChangedIn lists the regions of file that commit changed.
func ChangedIn(root, commit, file string) []string {
	return regions.Regions(file, at(root, commit+"^", file), at(root, commit, file))
}

// Pending lists the regions of file whose change is not on ref yet: in the work tree, or in a local commit or
// stash ref does not have.
func Pending(root, ref, file string) []string {
	now, _ := ReadText(filepath.Join(root, file))
	found := regions.Regions(file, at(root, ref, file), now)
	tips := []string{"--branches"}
	if _, ok := Git(root, "rev-parse", "-q", "--verify", "refs/stash"); ok {
		tips = append(tips, "refs/stash")
	}
	listed, _ := Git(root, append(append([]string{"rev-list", "--max-count=" + strconv.Itoa(unpushed)}, tips...),
		"--not", ref, "--", file)...)
	for _, commit := range strings.Fields(listed) {
		found = union(found, ChangedIn(root, commit, file))
	}
	return union(nil, found)
}
