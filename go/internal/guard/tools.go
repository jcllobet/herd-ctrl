package guard

import (
	"errors"
	"fmt"
	"strings"
	"unicode"
)

// ReadFile reads a file the edit names; nil is a file that does not exist.
type ReadFile func(path string) (*string, error)

// FileChange is what an edit tool call would do to one file; a nil side is a file that does not exist.
type FileChange struct {
	Path          string
	Before, After *string
}

// errNotApplied is an edit Pastor cannot replay on the file as it is, such as an old_string that is not there.
var errNotApplied = errors.New("the edit does not apply to the file")

const (
	begin, end          = "*** Begin Patch", "*** End Patch"
	addFile, deleteFile = "*** Add File: ", "*** Delete File: "
	updateFile, moveTo  = "*** Update File: ", "*** Move to: "
	endOfFile           = "*** End of File"
)

// Apply replays each edit tool on what it reads, without writing anything.
var Apply = map[string]func(input map[string]any, read ReadFile) ([]FileChange, error){
	"Edit": edit, "MultiEdit": multiEdit, "Write": write, "NotebookEdit": notebook, "apply_patch": patch,
}

func text(input map[string]any, key string) (string, error) {
	s, isString := input[key].(string)
	if !isString {
		return "", fmt.Errorf("%w: %s is not a string", errNotApplied, key)
	}
	return s, nil
}

func replace(current *string, old, updated string, all bool) (*string, error) {
	if current == nil {
		if old != "" {
			return nil, errNotApplied
		}
		return &updated, nil
	}
	if old == "" {
		return nil, errNotApplied
	}
	count := strings.Count(*current, old)
	if count == 0 || count > 1 && !all {
		return nil, errNotApplied
	}
	n := 1
	if all {
		n = -1
	}
	out := strings.Replace(*current, old, updated, n)
	return &out, nil
}

func edit(input map[string]any, read ReadFile) ([]FileChange, error) {
	path, err := text(input, "file_path")
	if err != nil {
		return nil, err
	}
	before, err := read(path)
	if err != nil {
		return nil, err
	}
	old, err := text(input, "old_string")
	if err != nil {
		return nil, err
	}
	updated, err := text(input, "new_string")
	if err != nil {
		return nil, err
	}
	after, err := replace(before, old, updated, input["replace_all"] == true)
	if err != nil {
		return nil, err
	}
	return []FileChange{{path, before, after}}, nil
}

func multiEdit(input map[string]any, read ReadFile) ([]FileChange, error) {
	path, err := text(input, "file_path")
	if err != nil {
		return nil, err
	}
	edits, ok := input["edits"].([]any)
	if !ok {
		return nil, errNotApplied
	}
	before, err := read(path)
	if err != nil {
		return nil, err
	}
	after := before
	for _, e := range edits {
		one, ok := e.(map[string]any)
		if !ok {
			return nil, errNotApplied
		}
		old, err := text(one, "old_string")
		if err != nil {
			return nil, err
		}
		updated, err := text(one, "new_string")
		if err != nil {
			return nil, err
		}
		if after, err = replace(after, old, updated, one["replace_all"] == true); err != nil {
			return nil, err
		}
	}
	return []FileChange{{path, before, after}}, nil
}

func write(input map[string]any, read ReadFile) ([]FileChange, error) {
	path, err := text(input, "file_path")
	if err != nil {
		return nil, err
	}
	content, err := text(input, "content")
	if err != nil {
		return nil, err
	}
	before, err := read(path)
	if err != nil {
		return nil, err
	}
	return []FileChange{{path, before, &content}}, nil
}

func notebook(input map[string]any, read ReadFile) ([]FileChange, error) {
	path, err := text(input, "notebook_path")
	if err != nil {
		return nil, err
	}
	before, err := read(path)
	if err != nil {
		return nil, err
	}
	if before == nil {
		empty := ""
		before = &empty
	}
	return []FileChange{{path, before, nil}}, nil
}

// splitlines is Python's str.splitlines: every line boundary Python knows, with the boundaries dropped.
func splitlines(s string) []string {
	var out []string
	start := 0
	runes := []rune(s)
	for i := 0; i < len(runes); i++ {
		switch runes[i] {
		case '\n', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', ' ', ' ':
			out = append(out, string(runes[start:i]))
			start = i + 1
		case '\r':
			out = append(out, string(runes[start:i]))
			if i+1 < len(runes) && runes[i+1] == '\n' {
				i++
			}
			start = i + 1
		}
	}
	if start < len(runes) {
		out = append(out, string(runes[start:]))
	}
	return out
}

func find(lines, wanted []string, start int, atEnd bool) (int, error) {
	if len(wanted) == 0 {
		return len(lines), nil
	}
	last := len(lines) - len(wanted)
	var starts []int
	if atEnd {
		if last >= 0 {
			starts = []int{last}
		}
	} else {
		for i := start; i <= last; i++ {
			starts = append(starts, i)
		}
	}
	for _, norm := range []func(string) string{
		func(s string) string { return s },
		func(s string) string { return strings.TrimRightFunc(s, unicode.IsSpace) },
		func(s string) string { return strings.TrimSpace(s) },
	} {
		for _, i := range starts {
			if i < start {
				continue
			}
			same := true
			for k, w := range wanted {
				if norm(lines[i+k]) != norm(w) {
					same = false
					break
				}
			}
			if same {
				return i, nil
			}
		}
	}
	return 0, errNotApplied
}

func update(content string, body []string) (string, error) {
	lines, cursor, i := splitlines(content), 0, 0
	for i < len(body) {
		anchor := ""
		if strings.HasPrefix(body[i], "@@") {
			anchor = strings.TrimSpace(body[i][2:])
			i++
		}
		if anchor != "" {
			at, err := find(lines, []string{anchor}, cursor, false)
			if err != nil {
				return "", err
			}
			cursor = at + 1
		}
		var old, updated []string
		for i < len(body) && !strings.HasPrefix(body[i], "@@") && body[i] != endOfFile {
			line := body[i]
			if line == "" {
				line = " "
			}
			switch line[0] {
			case ' ':
				old, updated = append(old, line[1:]), append(updated, line[1:])
			case '-':
				old = append(old, line[1:])
			case '+':
				updated = append(updated, line[1:])
			default:
				return "", errNotApplied
			}
			i++
		}
		atEnd := i < len(body) && body[i] == endOfFile
		if atEnd {
			i++
		}
		where, err := find(lines, old, cursor, atEnd)
		if err != nil {
			return "", err
		}
		lines = append(lines[:where], append(append([]string{}, updated...), lines[where+len(old):]...)...)
		cursor = where + len(updated)
	}
	return strings.Join(lines, "\n") + "\n", nil
}

func patch(input map[string]any, read ReadFile) ([]FileChange, error) {
	key := "input"
	if _, ok := input["command"]; ok {
		key = "command"
	}
	whole, err := text(input, key)
	if err != nil {
		return nil, err
	}
	lines := splitlines(whole)
	first, last := -1, -1
	for i, line := range lines {
		if strings.TrimSpace(line) == begin {
			first = i
			break
		}
	}
	for i := len(lines) - 1; first >= 0 && i > first; i-- {
		if strings.TrimSpace(lines[i]) == end {
			last = i
			break
		}
	}
	if first < 0 || last < 0 {
		return nil, errNotApplied
	}
	return patchOps(lines[first+1:last], read)
}

func patchOps(ops []string, read ReadFile) ([]FileChange, error) {
	var out []FileChange
	for i := 0; i < len(ops); {
		header := ops[i]
		i++
		var body []string
		for i < len(ops) && !strings.HasPrefix(ops[i], addFile) && !strings.HasPrefix(ops[i], deleteFile) &&
			!strings.HasPrefix(ops[i], updateFile) {
			body = append(body, ops[i])
			i++
		}
		changes, err := patchOp(header, body, read)
		if err != nil {
			return nil, err
		}
		out = append(out, changes...)
	}
	return out, nil
}

func patchOp(header string, body []string, read ReadFile) ([]FileChange, error) {
	switch {
	case strings.HasPrefix(header, addFile):
		path := strings.TrimSpace(header[len(addFile):])
		var b strings.Builder
		for _, line := range body {
			if !strings.HasPrefix(line, "+") {
				return nil, errNotApplied
			}
			b.WriteString(line[1:] + "\n")
		}
		before, err := read(path)
		after := b.String()
		return []FileChange{{path, before, &after}}, err
	case strings.HasPrefix(header, deleteFile):
		path := strings.TrimSpace(header[len(deleteFile):])
		before, err := read(path)
		if err != nil {
			return nil, err
		}
		if before == nil {
			return nil, errNotApplied
		}
		return []FileChange{{path, before, nil}}, nil
	case strings.HasPrefix(header, updateFile):
		return patchUpdate(strings.TrimSpace(header[len(updateFile):]), body, read)
	case strings.TrimSpace(header) != "":
		return nil, errNotApplied
	}
	return nil, nil
}

func patchUpdate(path string, body []string, read ReadFile) ([]FileChange, error) {
	before, err := read(path)
	if err != nil {
		return nil, err
	}
	if before == nil {
		return nil, errNotApplied
	}
	moved := ""
	if len(body) > 0 && strings.HasPrefix(body[0], moveTo) {
		moved, body = strings.TrimSpace(body[0][len(moveTo):]), body[1:]
	}
	after, err := update(*before, body)
	if err != nil {
		return nil, err
	}
	if moved == "" {
		return []FileChange{{path, before, &after}}, nil
	}
	there, err := read(moved)
	if err != nil {
		return nil, err
	}
	return []FileChange{{path, before, nil}, {moved, there, &after}}, nil
}
