package guard

import (
	"bufio"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

// The edit hook asks for HEAD and origin/main on every edit; reading them from the repository's files instead of
// starting git keeps the hook within Claude Code's limit. Anything unusual falls back to git.

func gitDirs(root string) (gitDir, common string, ok bool) {
	dot := filepath.Join(root, ".git")
	info, err := os.Stat(dot)
	if err != nil {
		return "", "", false
	}
	gitDir = dot
	if !info.IsDir() {
		raw, err := os.ReadFile(dot)
		line := strings.TrimSpace(string(raw))
		if err != nil || !strings.HasPrefix(line, "gitdir: ") {
			return "", "", false
		}
		gitDir = strings.TrimPrefix(line, "gitdir: ")
		if !filepath.IsAbs(gitDir) {
			gitDir = filepath.Join(root, gitDir)
		}
	}
	common = gitDir
	if raw, err := os.ReadFile(filepath.Join(gitDir, "commondir")); err == nil {
		common = strings.TrimSpace(string(raw))
		if !filepath.IsAbs(common) {
			common = filepath.Join(gitDir, common)
		}
	}
	return gitDir, common, true
}

func hex40(s string) bool {
	if len(s) != 40 && len(s) != 64 {
		return false
	}
	for _, c := range s {
		if !('0' <= c && c <= '9' || 'a' <= c && c <= 'f') {
			return false
		}
	}
	return true
}

// readRef resolves a ref by its files: loose, then packed, following symbolic refs a few levels.
func readRef(gitDir, common, ref string) (string, bool) {
	for depth := 0; depth < 5; depth++ {
		dir := common
		if ref == "HEAD" {
			dir = gitDir
		}
		raw, err := os.ReadFile(filepath.Join(dir, filepath.FromSlash(ref)))
		if err == nil {
			value := strings.TrimSpace(string(raw))
			if target, symbolic := strings.CutPrefix(value, "ref: "); symbolic {
				ref = target
				continue
			}
			return value, hex40(value)
		}
		return packed(common, ref)
	}
	return "", false
}

func packed(common, ref string) (string, bool) {
	f, err := os.Open(filepath.Join(common, "packed-refs"))
	if err != nil {
		return "", false
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		sha, name, ok := strings.Cut(sc.Text(), " ")
		if ok && name == ref && hex40(sha) {
			return sha, true
		}
	}
	return "", false
}

// Resolve is the commit a ref of root's repository names, or "".
func Resolve(root, ref string) string {
	if gitDir, common, ok := gitDirs(root); ok {
		if sha, ok := readRef(gitDir, common, ref); ok {
			return sha
		}
		// Loose refs and packed-refs are the whole store unless the repository uses reftable, so a miss
		// here is a missing ref; asking git again would start a process on every edit for nothing.
		if _, err := os.Stat(filepath.Join(common, "reftable")); err != nil {
			return ""
		}
	}
	out, ok := Git(root, "rev-parse", "--verify", "-q", ref)
	if !ok {
		return ""
	}
	return strings.TrimSpace(out)
}

type behindKey struct{ root, head, tip, files string }

var (
	behindMu sync.Mutex
	upToDate = map[behindKey]bool{}
)

// BehindNow is behind for the edit hook: a checkout whose HEAD is origin/main's tip, or that was found up to date
// for these files at the same HEAD and tip, is not asked again.
func BehindNow(root string, files []string, landed map[string][]string) string {
	if len(landed) > 0 {
		return behind(root, files, landed)
	}
	head := Resolve(root, "HEAD")
	_, tip := Main(root)
	if tip == "" || head == tip {
		return ""
	}
	key := behindKey{root, head, tip, strings.Join(union(nil, files), "\x00")}
	behindMu.Lock()
	known := upToDate[key]
	behindMu.Unlock()
	if known {
		return ""
	}
	commit := behind(root, files, landed)
	if commit == "" {
		behindMu.Lock()
		if len(upToDate) > 1000 {
			upToDate = map[behindKey]bool{}
		}
		upToDate[key] = true
		behindMu.Unlock()
	}
	return commit
}
