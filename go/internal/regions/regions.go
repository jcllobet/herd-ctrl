// Package regions names the parts of a file an edit changes, so a task can hold one function of a file while
// another task edits the next one. A region is a Python function or class by its dotted name (deliver,
// Cart.total), <module> for the lines outside them, or * for the whole file and for any file that is not Python.
package regions

import (
	"path"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

const (
	WholeFile  = "*"
	Module     = "<module>"
	MaxRegion  = 200
	MaxRegions = 50
	MaxFile    = 1000
)

// Overlaps says whether two regions of one file overlap: either is the whole file, they are equal, or one is a
// symbol inside the other.
func Overlaps(a, b string) bool {
	return a == WholeFile || b == WholeFile || a == b || strings.HasPrefix(a, b+".") || strings.HasPrefix(b, a+".")
}

// IsRegion: *, <module>, or a symbol such as deliver or Cart.total.
func IsRegion(region string) bool {
	if region == WholeFile || region == Module {
		return true
	}
	if utf8.RuneCountInString(region) > MaxRegion {
		return false
	}
	for _, part := range strings.Split(region, ".") {
		if !identifier(part) {
			return false
		}
	}
	return true
}

func identifier(part string) bool {
	if part == "" {
		return false
	}
	for i, r := range part {
		if !(r == '_' || unicode.IsLetter(r) || i > 0 && (unicode.IsDigit(r) || unicode.Is(unicode.Mn, r) ||
			unicode.Is(unicode.Mc, r) || unicode.Is(unicode.Pc, r))) {
			return false
		}
	}
	return true
}

// IsFile: a path inside the repository, from its top folder, already in its simplest form.
func IsFile(p string) bool {
	if p == "" || len(p) > MaxFile || strings.HasPrefix(p, "/") || strings.ContainsAny(p, "\\\x00") {
		return false
	}
	return path.Clean(p) == p && !strings.HasPrefix(p, "../") && p != ".."
}

func Label(file, region string) string { return file + "#" + region }

// Splits says whether a file can be divided into regions at all: today only Python.
func Splits(file string) bool { return strings.HasSuffix(file, ".py") }

// Regions lists the regions of file that differ between before and after. A nil side is a file that does not
// exist. Anything Pastor cannot split into regions, such as a file that is not Python or does not parse, is
// the whole file.
func Regions(file string, before, after *string) []string {
	if before != nil && after != nil && *before == *after || before == nil && after == nil {
		return []string{}
	}
	if before == nil || after == nil || !Splits(file) {
		return []string{WholeFile}
	}
	old, err := parse(*before)
	if err != nil {
		return []string{WholeFile}
	}
	updated, err := parse(*after)
	if err != nil {
		return []string{WholeFile}
	}
	touched := changed(old, updated)
	if len(touched) > MaxRegions {
		return []string{WholeFile}
	}
	out := make([]string, 0, len(touched))
	for name := range touched {
		if !IsRegion(name) {
			return []string{WholeFile}
		}
		out = append(out, name)
	}
	sort.Strings(out)
	return out
}

// slide moves a run of added or removed lines up and down over the equal lines around it, since the diff could
// have placed it anywhere among them, as git may.
func slide(lines []string, start, end int) (int, int) {
	up := 0
	for start-up > 0 && lines[start-up-1] == lines[end-up-1] {
		up++
	}
	down := 0
	for end+down < len(lines) && lines[start+down] == lines[end+down] {
		down++
	}
	return up, down
}

func owners(p *parsed, from, to int) []string {
	from, to = max(from, 0), min(to, len(p.owner))
	if from >= to {
		return nil
	}
	return p.owner[from:to]
}

func changed(old, updated *parsed) map[string]bool {
	touched := map[string]bool{}
	for _, op := range opcodes(old.lines, updated.lines) {
		if op.tag == 'e' {
			continue
		}
		up, down := 0, 0
		switch op.tag {
		case 'd':
			up, down = slide(old.lines, op.i1, op.i2)
		case 'i':
			up, down = slide(updated.lines, op.j1, op.j2)
		}
		own := map[string]bool{}
		for _, name := range owners(old, op.i1-up, op.i2+down) {
			own[name] = true
		}
		for _, name := range owners(updated, op.j1-up, op.j2+down) {
			own[name] = true
		}
		for name := range own {
			touched[name] = true
		}
		for _, i := range []int{op.i1 - up - 1, op.i2 + down} {
			if i < 0 || i >= len(old.lines) || old.owner[i] == Module {
				continue
			}
			name, apart := old.owner[i], true
			for o := range own {
				if Overlaps(name, o) {
					apart = false
				}
			}
			if apart {
				touched[name] = true
			}
		}
	}
	return touched
}
