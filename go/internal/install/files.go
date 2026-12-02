package install

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

var (
	pastorCommand = regexp.MustCompile(`(^|[/'"\s])pastor'?\s+hook\s+(session|stop|pre|post|linger|rewake|statusline)\b`)
	pastorScript  = regexp.MustCompile(`/local/hooks/(session|pre|post|linger|rewake)\.sh\b`)
	pastorRoute   = regexp.MustCompile(`^http://127\.0\.0\.1:\d+/hook/[a-z-]+\?harness=`)
	tableEnd      = regexp.MustCompile(`^\s*($|#|\[)`)
	headingLine   = regexp.MustCompile(`^#{1,2}\s`)
)

// Hook is one handler pastor install adds to a harness event, with its matcher when the event takes one.
type Hook struct {
	Event   string
	Handler *Object
	Matcher string
}

// Change is one file pastor install writes: its path, its text before (nil when it did not exist) and after.
type Change struct {
	Path   string
	Old    *string
	New    string
	Secret bool
}

func read(path string) (*string, error) {
	raw, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, platform.Errorf("invalid_input", "Check the file's permissions, then run pastor install again.",
			"cannot read %s: %v", path, err)
	}
	s := string(raw)
	return &s, nil
}

func text(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// write writes a change through a temporary file in the same folder, keeping the file's mode, and says what it did.
func write(c Change) (string, error) {
	if c.Old != nil && *c.Old == c.New {
		return "unchanged " + c.Path, nil
	}
	target, err := filepath.EvalSymlinks(c.Path)
	if err != nil {
		target = c.Path
	}
	if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
		return "", err
	}
	mode := fs.FileMode(0o644)
	if c.Secret {
		mode = 0o600
	} else if info, err := os.Stat(target); err == nil {
		mode = info.Mode().Perm()
	}
	if err := platform.WriteFile(target, []byte(c.New), mode); err != nil {
		return "", err
	}
	return "wrote " + c.Path, nil
}

func notShaped(path, why string) error {
	return platform.Errorf("invalid_input", "Fix or move that file, then run pastor install again.", "%s was left as it is: %s", path, why)
}

// events are the harness events a hook table installs for, each once, in the order it installs them: what
// pastor doctor must find in a project's settings.
func events(hooks []Hook) []string {
	var out []string
	for _, h := range hooks {
		if !slices.Contains(out, h.Event) {
			out = append(out, h.Event)
		}
	}
	return out
}

// ourHandlers lists the handlers pastor install wrote for one event, across its groups.
func ourHandlers(hooks *Object, event string) []*Object {
	var out []*Object
	groups, _ := hooks.Get(event)
	for _, g := range asList(groups) {
		group, ok := g.(*Object)
		if !ok {
			continue
		}
		handlers, _ := group.Get("hooks")
		for _, h := range asList(handlers) {
			if ours, ok := h.(*Object); ok && isPastor(h) {
				out = append(out, ours)
			}
		}
	}
	return out
}

// isPastor says whether a hook handler is one pastor install wrote, by this binary or by the reference's scripts.
func isPastor(handler any) bool {
	h, ok := handler.(*Object)
	if !ok {
		return false
	}
	command, _ := h.vals["command"].(string)
	url, _ := h.vals["url"].(string)
	return pastorCommand.MatchString(command) || pastorScript.MatchString(command) || pastorRoute.MatchString(url)
}

// mergeHooks puts our handlers in each event, replacing Pastor's old ones where they stood and keeping every
// other handler.
func mergeHooks(hooks *Object, ours []Hook, path string) (*Object, error) {
	merged := hooks.Copy()
	var order []string
	same := map[string][]Hook{}
	for _, h := range ours {
		if _, ok := same[h.Event]; !ok {
			order = append(order, h.Event)
		}
		same[h.Event] = append(same[h.Event], h)
	}
	for _, event := range order {
		kept, at, err := withoutPastor(merged, event, path)
		if err != nil {
			return nil, err
		}
		var handlers []any
		for _, h := range same[event] {
			handlers = append(handlers, h.Handler)
		}
		group := Obj("hooks", handlers)
		if m := same[event][0].Matcher; m != "" {
			group = Obj("matcher", m, "hooks", handlers)
		}
		if at < 0 {
			at = len(kept)
		}
		kept = append(kept[:at:at], append([]any{group}, kept[at:]...)...)
		merged.Set(event, kept)
	}
	return merged, nil
}

// withoutPastor is an event's groups with Pastor's handlers taken out, and where the first of them stood.
func withoutPastor(hooks *Object, event, path string) ([]any, int, error) {
	value, ok := hooks.Get(event)
	if !ok {
		return nil, -1, nil
	}
	groups, ok := value.([]any)
	if !ok {
		return nil, -1, notShaped(path, "hooks."+event+" is not a list")
	}
	kept, at := []any{}, -1
	for _, group := range groups {
		g, _ := group.(*Object)
		var handlers []any
		if g != nil {
			v, _ := g.Get("hooks")
			handlers, _ = v.([]any)
		}
		pastor := false
		for _, h := range handlers {
			pastor = pastor || isPastor(h)
		}
		if !pastor {
			kept = append(kept, group)
			continue
		}
		if at < 0 {
			at = len(kept)
		}
		var theirs []any
		for _, h := range handlers {
			if !isPastor(h) {
				theirs = append(theirs, h)
			}
		}
		if len(theirs) > 0 {
			c := g.Copy()
			c.Set("hooks", theirs)
			kept = append(kept, c)
		}
	}
	return kept, at, nil
}

// removeHooks takes every Pastor handler out of hooks, and drops an event left with no group.
func removeHooks(hooks *Object, path string) (*Object, error) {
	out := hooks.Copy()
	for _, event := range hooks.Keys() {
		kept, at, err := withoutPastor(hooks, event, path)
		if err != nil {
			return nil, err
		}
		switch {
		case at < 0:
		case len(kept) == 0:
			out.Delete(event)
		default:
			out.Set(event, kept)
		}
	}
	return out, nil
}

func jsonObject(old *string, path string) (*Object, error) {
	if old == nil || strings.TrimSpace(*old) == "" {
		return NewObject(), nil
	}
	v, err := decodeJSON([]byte(*old))
	if err != nil {
		return nil, notShaped(path, fmt.Sprintf("it is not valid JSON (%v)", err))
	}
	o, ok := v.(*Object)
	if !ok {
		return nil, notShaped(path, "it is not a JSON object")
	}
	return o, nil
}

func objectAt(o *Object, key, path string) (*Object, error) {
	v, ok := o.Get(key)
	if !ok {
		return NewObject(), nil
	}
	inner, ok := v.(*Object)
	if !ok {
		return nil, notShaped(path, key+" is not an object")
	}
	return inner, nil
}

// jsonText is the new file's text, or the old text byte for byte when nothing in it changed.
func jsonText(old *string, before, after *Object) string {
	if old != nil && equalJSON(before, after) {
		return *old
	}
	return encodeJSON(after) + "\n"
}

func splitKeepEnds(s string) []string {
	var lines []string
	for s != "" {
		i := strings.IndexByte(s, '\n')
		if i < 0 {
			lines = append(lines, s)
			break
		}
		lines = append(lines, s[:i+1])
		s = s[i+1:]
	}
	return lines
}

// withSection puts section in place of the first heading-led copy of it, removes the other copies, or appends it.
func withSection(old *string, heading, section string) string {
	lines := splitKeepEnds(text(old))
	var starts []int
	for i, line := range lines {
		if strings.TrimRight(line, " \t\r\n") == heading {
			starts = append(starts, i)
		}
	}
	if len(starts) == 0 {
		base := strings.TrimRight(text(old), "\n")
		if base == "" {
			return section
		}
		return base + "\n\n" + section
	}
	var rest []string
	for n, start := range starts {
		end := len(lines)
		for j := start + 1; j < len(lines); j++ {
			if headingLine.MatchString(lines[j]) {
				end = j
				break
			}
		}
		stop := len(lines)
		if n+1 < len(starts) {
			stop = starts[n+1]
		}
		if end < stop {
			rest = append(rest, lines[end:stop]...)
		}
	}
	out := strings.Join(lines[:starts[0]], "") + section
	if len(rest) > 0 {
		out += "\n"
	}
	return out + strings.Join(rest, "")
}

// withoutSection removes every copy of the section that starts at heading.
func withoutSection(old string, heading string) string {
	lines := splitKeepEnds(old)
	var out []string
	for i := 0; i < len(lines); i++ {
		if strings.TrimRight(lines[i], " \t\r\n") != heading {
			out = append(out, lines[i])
			continue
		}
		j := i + 1
		for j < len(lines) && !headingLine.MatchString(lines[j]) {
			j++
		}
		i = j - 1
	}
	joined := strings.Join(out, "")
	if strings.TrimSpace(joined) == "" {
		return ""
	}
	return strings.TrimRight(joined, "\n") + "\n"
}

// withTable puts table in place of the TOML table whose header matches, or appends it.
func withTable(old *string, header *regexp.Regexp, table string) string {
	lines := splitKeepEnds(text(old))
	start := -1
	for i, line := range lines {
		if header.MatchString(strings.TrimRight(line, "\r\n")) {
			start = i
			break
		}
	}
	if start < 0 {
		base := strings.TrimRight(text(old), "\n")
		if base == "" {
			return table
		}
		return base + "\n\n" + table
	}
	end := len(lines)
	for j := start + 1; j < len(lines); j++ {
		if tableEnd.MatchString(strings.TrimRight(lines[j], "\r\n")) {
			end = j
			break
		}
	}
	return strings.Join(lines[:start], "") + table + strings.Join(lines[end:], "")
}

// withoutTable removes the TOML table whose header matches, with the blank line that set it apart.
func withoutTable(old string, header *regexp.Regexp) string {
	lines := splitKeepEnds(old)
	for i, line := range lines {
		if !header.MatchString(strings.TrimRight(line, "\r\n")) {
			continue
		}
		end := len(lines)
		for j := i + 1; j < len(lines); j++ {
			if tableEnd.MatchString(strings.TrimRight(lines[j], "\r\n")) {
				end = j
				break
			}
		}
		start := i
		if start > 0 && strings.TrimSpace(lines[start-1]) == "" {
			start--
		}
		return strings.Join(lines[:start], "") + strings.Join(lines[end:], "")
	}
	return old
}

// tomlValue writes a value as TOML, with inline tables in their keys' order.
func tomlValue(v any) string {
	switch x := v.(type) {
	case bool:
		return fmt.Sprint(x)
	case int:
		return fmt.Sprint(x)
	case string:
		var b strings.Builder
		writeString(&b, x)
		return b.String()
	case []any:
		parts := make([]string, len(x))
		for i, item := range x {
			parts[i] = tomlValue(item)
		}
		return "[" + strings.Join(parts, ",") + "]"
	case *Object:
		parts := make([]string, 0, x.Len())
		for _, k := range x.keys {
			parts = append(parts, k+"="+tomlValue(x.vals[k]))
		}
		return "{" + strings.Join(parts, ",") + "}"
	}
	panic(fmt.Sprintf("no TOML form for %T", v))
}

var plainWord = regexp.MustCompile(`^[A-Za-z0-9_@%+=:,./-]+$`)

// quote quotes a word for sh.
func quote(s string) string {
	if s != "" && plainWord.MatchString(s) {
		return s
	}
	return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
}

// split splits a command line as sh would, for the quoting quote writes and plain double quotes.
func split(line string) []string {
	var words []string
	var cur strings.Builder
	in, started := byte(0), false
	for i := 0; i < len(line); i++ {
		c := line[i]
		switch {
		case in == '\'':
			if c == '\'' {
				in = 0
			} else {
				cur.WriteByte(c)
			}
		case in == '"':
			if c == '"' {
				in = 0
			} else if c == '\\' && i+1 < len(line) && strings.IndexByte(`"\$`+"`", line[i+1]) >= 0 {
				i++
				cur.WriteByte(line[i])
			} else {
				cur.WriteByte(c)
			}
		case c == '\'' || c == '"':
			in, started = c, true
		case c == '\\' && i+1 < len(line):
			i++
			cur.WriteByte(line[i])
			started = true
		case c == ' ' || c == '\t' || c == '\n':
			if started {
				words = append(words, cur.String())
				cur.Reset()
				started = false
			}
		default:
			cur.WriteByte(c)
			started = true
		}
	}
	if started {
		words = append(words, cur.String())
	}
	return words
}
