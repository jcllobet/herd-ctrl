package install

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const manifestFile = "installed.json"

// entry is what pastor install knows about one file it wrote: the bytes and mode it had before (none when it
// did not exist), the hash of what install last wrote, the installs that need it, and the folders it made.
type entry struct {
	Before *string  `json:"before"`
	Mode   uint32   `json:"mode"`
	After  string   `json:"after"`
	By     []string `json:"by"`
	Made   []string `json:"made"`
	Kind   string   `json:"kind"`
	Order  int      `json:"order"`
}

type manifest struct {
	path  string
	Files map[string]*entry `json:"files"`
}

func owner(project, harness string) string { return realpath(project) + "#" + harness }

func loadManifest(home string) *manifest {
	m := &manifest{path: filepath.Join(home, manifestFile), Files: map[string]*entry{}}
	if raw, err := os.ReadFile(m.path); err == nil {
		if err := json.Unmarshal(raw, m); err != nil {
			// Without it pastor install --remove has nothing to put back, so it says so rather than reporting
			// that the project was never set up.
			platform.Log("install.manifest_unreadable", "file", m.path, "error", err.Error())
		}
	}
	if m.Files == nil {
		m.Files = map[string]*entry{}
	}
	return m
}

func (m *manifest) save() error {
	if len(m.Files) == 0 {
		err := os.Remove(m.path)
		if os.IsNotExist(err) {
			return nil
		}
		return err
	}
	raw, _ := json.MarshalIndent(m, "", " ")
	if err := os.MkdirAll(filepath.Dir(m.path), 0o700); err != nil {
		return err
	}
	return platform.WriteFile(m.path, raw, 0o600)
}

func sum(s *string) string {
	if s == nil {
		return ""
	}
	h := sha256.Sum256([]byte(*s))
	return hex.EncodeToString(h[:])
}

func encodeBytes(s *string) *string {
	if s == nil {
		return nil
	}
	e := base64.StdEncoding.EncodeToString([]byte(*s))
	return &e
}

func decodeBytes(s *string) *string {
	if s == nil {
		return nil
	}
	raw, _ := base64.StdEncoding.DecodeString(*s)
	d := string(raw)
	return &d
}

// missingDirs are the folders above path that do not exist yet, deepest first.
func missingDirs(path string) []string {
	var out []string
	for dir := filepath.Dir(path); ; dir = filepath.Dir(dir) {
		if _, err := os.Stat(dir); err == nil || filepath.Dir(dir) == dir {
			return out
		}
		out = append(out, dir)
	}
}

func kindOf(path string) string {
	switch base := filepath.Base(path); {
	case base == "settings.json" && filepath.Base(filepath.Dir(path)) == ".claude":
		return "claude-settings"
	case base == "settings.local.json":
		return "local-settings"
	case base == ".mcp.json":
		return "mcp-json"
	case base == "CLAUDE.md" || base == "AGENTS.md":
		return "section"
	case base == "hooks.json":
		return "codex-hooks"
	case base == "config.toml":
		return "codex-config"
	case base == "exclude":
		return "exclude"
	case base == client.ResumeFile || base == client.AnswersOffFile || base == client.TakeoversFile:
		return "list"
	}
	return "file"
}

// apply writes the changes in order, recording each file's state before its first install.
func (o *Options) apply(harness string, changes []Change, out io.Writer) error {
	m := loadManifest(o.Home)
	by := owner(o.Project, harness)
	for _, c := range changes {
		path, _ := filepath.Abs(c.Path)
		made := missingDirs(path)
		e := m.Files[path]
		if e == nil {
			e = &entry{Before: encodeBytes(c.Old), Made: made, Kind: kindOf(path), Order: m.next()}
			if info, err := os.Stat(path); err == nil {
				e.Mode = uint32(info.Mode().Perm())
			}
			m.Files[path] = e
		}
		said, err := write(c)
		if err != nil {
			m.save()
			return err
		}
		e.After = sum(&c.New)
		if !slices.Contains(e.By, by) {
			e.By = append(e.By, by)
		}
		fmt.Fprintln(out, said)
	}
	return m.save()
}

func (m *manifest) next() int {
	n := 0
	for _, e := range m.Files {
		n = max(n, e.Order+1)
	}
	return n
}

// release drops one install's claim on path; true when no install needs it any more.
func (m *manifest) release(path, by string) bool {
	e := m.Files[path]
	if e == nil {
		return false
	}
	var kept []string
	for _, b := range e.By {
		if b != by {
			kept = append(kept, b)
		}
	}
	e.By = kept
	return len(kept) == 0
}

// remove takes Pastor out of the project: every file only this install needed goes back to what it was, and a
// project list shared with other installs loses just this project.
func (o *Options) remove(harness string) error {
	m := loadManifest(o.Home)
	by := owner(o.Project, harness)
	var free, shared []string
	for path, e := range m.Files {
		if !slices.Contains(e.By, by) {
			continue
		}
		if m.release(path, by) {
			free = append(free, path)
		} else {
			shared = append(shared, path)
		}
	}
	if len(free)+len(shared) == 0 {
		fmt.Fprintf(o.Out, "pastor install never set up %s for %s; nothing to remove.\n", o.Project, harness)
		return nil
	}
	sort.Slice(free, func(i, j int) bool { return m.Files[free[i]].Order > m.Files[free[j]].Order })
	said, err := m.restore(free, o.Project)
	for _, line := range said {
		fmt.Fprintln(o.Out, line)
	}
	if err != nil {
		m.save()
		return err
	}
	for _, path := range shared {
		if m.Files[path].Kind == "list" {
			line, err := dropFromList(path, realpath(o.Project), nil)
			if err != nil {
				return err
			}
			fmt.Fprintln(o.Out, line)
		}
	}
	if err := m.save(); err != nil {
		return err
	}
	fmt.Fprintf(o.Out, "Pastor is removed from %s for %s.\n", o.Project, harness)
	return nil
}

// restore puts each file back as it was before its first install, or, when the person changed it since, takes
// only Pastor's part out of it.
func (m *manifest) restore(paths []string, project string) ([]string, error) {
	var said []string
	for _, path := range paths {
		e := m.Files[path]
		current, err := read(path)
		if err != nil {
			return said, err
		}
		before := decodeBytes(e.Before)
		var line string
		switch {
		case e.Kind == "list":
			line, err = dropFromList(path, realpath(project), before)
		case current == nil || sum(current) == e.After:
			line, err = putBack(path, before, fs.FileMode(e.Mode))
		default:
			line, err = strip(path, e.Kind, *current, before)
		}
		if err != nil {
			return said, err
		}
		said = append(said, line)
		for _, dir := range e.Made {
			os.Remove(dir)
		}
		delete(m.Files, path)
	}
	return said, nil
}

func putBack(path string, before *string, mode fs.FileMode) (string, error) {
	if before == nil {
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return "", err
		}
		return "removed " + path, nil
	}
	if err := os.WriteFile(path, []byte(*before), mode); err != nil {
		return "", err
	}
	if err := os.Chmod(path, mode); err != nil {
		return "", err
	}
	return "restored " + path, nil
}

func dropFromList(path, project string, before *string) (string, error) {
	current, err := read(path)
	if err != nil || current == nil {
		return "unchanged " + path, err
	}
	var kept []string
	for _, p := range listOf(current) {
		if p != project {
			kept = append(kept, p)
		}
	}
	switch {
	case before != nil && equalLists(kept, listOf(before)):
		return putBack(path, before, 0o644)
	case len(kept) == 0 && before == nil:
		return putBack(path, nil, 0)
	}
	_, err = write(Change{Path: path, Old: current, New: listText(kept)})
	return "took " + project + " out of " + path, err
}

func equalLists(a, b []string) bool {
	a, b = append([]string{}, a...), append([]string{}, b...)
	sort.Strings(a)
	sort.Strings(b)
	return strings.Join(a, "\n") == strings.Join(b, "\n")
}

// strip takes Pastor's part out of a file the person changed after install, keeping the rest of their edits.
func strip(path, kind, current string, before *string) (string, error) {
	var next string
	switch kind {
	case "section":
		next = withoutSection(current, heading)
	case "codex-config":
		next = withoutTable(current, mcpTable)
	case "exclude":
		next = strings.Replace(current, "/.claude/settings.local.json\n", "", 1)
	case "claude-settings", "mcp-json", "local-settings", "codex-hooks":
		o, err := jsonObject(&current, path)
		if err != nil {
			return "", err
		}
		stripped, err := stripJSON(kind, o, path)
		if err != nil {
			return "", err
		}
		if stripped.Len() == 0 && before == nil {
			return putBack(path, nil, 0)
		}
		next = encodeJSON(stripped) + "\n"
	default:
		return path + " changed since pastor install; left as it is", nil
	}
	if next == "" && before == nil {
		return putBack(path, nil, 0)
	}
	if _, err := write(Change{Path: path, Old: &current, New: next}); err != nil {
		return "", err
	}
	return "took Pastor out of " + path + ", which changed since pastor install; your edits stay", nil
}

func stripJSON(kind string, o *Object, path string) (*Object, error) {
	out := o.Copy()
	dropEmpty := func(key string) {
		v, _ := out.Get(key)
		if inner, ok := v.(*Object); ok && inner.Len() == 0 {
			out.Delete(key)
		}
	}
	switch kind {
	case "claude-settings", "codex-hooks":
		hooks, err := objectAt(out, "hooks", path)
		if err != nil {
			return nil, err
		}
		if hooks, err = removeHooks(hooks, path); err != nil {
			return nil, err
		}
		out.Set("hooks", hooks)
		dropEmpty("hooks")
		if kind == "codex-hooks" {
			break
		}
		if line, ok := out.Get("statusLine"); ok {
			if obj, ok := line.(*Object); ok && isPastor(obj) {
				if own := ownStatusLine(out); own != "" {
					out.Set("statusLine", Obj("type", "command", "command", own))
				} else {
					out.Delete("statusLine")
				}
			}
		}
		if v, ok := out.Get("enabledMcpjsonServers"); ok {
			var kept []any
			for _, s := range strs(asList(v)) {
				if s != "pastor" {
					kept = append(kept, s)
				}
			}
			if len(kept) == 0 {
				out.Delete("enabledMcpjsonServers")
			} else {
				out.Set("enabledMcpjsonServers", kept)
			}
		}
	case "mcp-json":
		servers, err := objectAt(out, "mcpServers", path)
		if err != nil {
			return nil, err
		}
		servers = servers.Copy()
		servers.Delete("pastor")
		out.Set("mcpServers", servers)
		dropEmpty("mcpServers")
	case "local-settings":
		env, err := objectAt(out, "env", path)
		if err != nil {
			return nil, err
		}
		env = env.Copy()
		env.Delete(keyEnv)
		out.Set("env", env)
		dropEmpty("env")
	}
	return out, nil
}

func asList(v any) []any { l, _ := v.([]any); return l }
