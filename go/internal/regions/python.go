package regions

import (
	"errors"
	"strings"
	"unicode"
)

// parsed is a Python file split into lines, each with the region that owns it: the innermost def or class whose
// lines (from its first decorator to the end of its body) hold it, else <module>. The reference reads this from
// Python's ast; here a tokenizer finds the logical lines and their indentation, which is all the ast told it.
type parsed struct {
	lines []string
	owner []string
}

var (
	errSyntax = errors.New("not Python Pastor can read")
	opens     = map[rune]rune{')': '(', ']': '[', '}': '{'}
)

// logical is one Python statement line: the physical lines it spans, its indentation and its first tokens.
type logical struct {
	first, last int
	indent      int
	tokens      []string
	colon       bool
}

type definition struct {
	start, line, end, indent int
	name                     string
}

func splitLines(source string) []string {
	parts := strings.Split(source, "\n")
	tail := parts[len(parts)-1]
	parts = parts[:len(parts)-1]
	lines := make([]string, 0, len(parts)+1)
	for _, p := range parts {
		lines = append(lines, p+"\n")
	}
	if tail != "" {
		lines = append(lines, tail)
	}
	return lines
}

func parse(source string) (*parsed, error) {
	if strings.Contains(strings.ReplaceAll(source, "\r\n", ""), "\r") || strings.Contains(source, "\x00") {
		return nil, errSyntax
	}
	p := &parsed{lines: splitLines(source)}
	p.owner = make([]string, len(p.lines))
	for i := range p.owner {
		p.owner[i] = Module
	}
	statements, err := tokenize(source)
	if err != nil {
		return nil, err
	}
	defs, err := definitions(statements)
	if err != nil {
		return nil, err
	}
	for _, d := range defs {
		for i := d.start; i <= d.end && i < len(p.owner); i++ {
			p.owner[i] = d.name
		}
	}
	return p, nil
}

// definitions finds every def, async def and class, in source order, named by the defs and classes around it.
func definitions(statements []logical) ([]definition, error) {
	if err := checkIndents(statements); err != nil {
		return nil, err
	}
	var defs []definition
	for n, s := range statements {
		name, ok, err := defined(s.tokens)
		if err != nil {
			return nil, err
		}
		if !ok {
			continue
		}
		d := definition{start: s.first, line: s.first, end: s.last, indent: s.indent, name: name}
		for k := n - 1; k >= 0 && statements[k].indent == s.indent && first(statements[k]) == "@"; k-- {
			d.start = statements[k].first
		}
		for k := n + 1; k < len(statements) && statements[k].indent > s.indent; k++ {
			d.end = statements[k].last
		}
		for k := len(defs) - 1; k >= 0; k-- {
			if parent := defs[k]; parent.line < d.line && d.line <= parent.end && parent.indent < d.indent {
				d.name = parent.name + "." + d.name
				break
			}
		}
		defs = append(defs, d)
	}
	return defs, nil
}

func first(s logical) string {
	if len(s.tokens) == 0 {
		return ""
	}
	return s.tokens[0]
}

func defined(tokens []string) (string, bool, error) {
	at := 0
	if len(tokens) > 1 && tokens[0] == "async" && tokens[1] == "def" {
		at = 1
	}
	if len(tokens) == 0 || tokens[at] != "def" && tokens[at] != "class" {
		return "", false, nil
	}
	if len(tokens) <= at+1 || !identifier(tokens[at+1]) {
		return "", false, errSyntax
	}
	return tokens[at+1], true, nil
}

// checkIndents refuses what Python refuses: a deeper line that follows no block header, and a shallower one
// that returns to no enclosing level.
func checkIndents(statements []logical) error {
	levels := []int{0}
	for n, s := range statements {
		top := levels[len(levels)-1]
		if n > 0 && statements[n-1].colon && s.indent <= top {
			return errSyntax
		}
		switch {
		case s.indent > top:
			if n == 0 || !statements[n-1].colon {
				return errSyntax
			}
			levels = append(levels, s.indent)
		case s.indent < top:
			for len(levels) > 0 && levels[len(levels)-1] > s.indent {
				levels = levels[:len(levels)-1]
			}
			if len(levels) == 0 || levels[len(levels)-1] != s.indent {
				return errSyntax
			}
		}
	}
	if len(statements) > 0 && statements[len(statements)-1].colon {
		return errSyntax
	}
	for n, s := range statements {
		if first(s) != "@" {
			continue
		}
		if n+1 == len(statements) || statements[n+1].indent != s.indent {
			return errSyntax
		}
		if _, ok, _ := defined(statements[n+1].tokens); !ok && first(statements[n+1]) != "@" {
			return errSyntax
		}
	}
	return nil
}

type tokenizer struct {
	src        []rune
	at, line   int
	depth      int
	open       []rune
	statements []logical
	current    *logical
}

func tokenize(source string) ([]logical, error) {
	t := &tokenizer{src: []rune(source)}
	for t.at < len(t.src) {
		if t.current == nil {
			if err := t.lineStart(); err != nil {
				return nil, err
			}
			continue
		}
		if err := t.step(); err != nil {
			return nil, err
		}
	}
	if t.depth != 0 {
		return nil, errSyntax
	}
	t.end()
	return t.statements, nil
}

// lineStart measures a physical line's indentation and starts a logical line there, unless the line is blank
// or holds only a comment.
func (t *tokenizer) lineStart() error {
	col := 0
	for t.at < len(t.src) {
		switch t.src[t.at] {
		case ' ':
			col++
		case '\t':
			col = (col/8 + 1) * 8
		case '\f':
			col = 0
		default:
			goto measured
		}
		t.at++
	}
measured:
	if t.at >= len(t.src) {
		return nil
	}
	switch c := t.src[t.at]; {
	case c == '#':
		t.skipComment()
		return nil
	case c == '\n':
		t.at++
		t.line++
		return nil
	case c == '\r' && t.at+1 < len(t.src) && t.src[t.at+1] == '\n':
		t.at += 2
		t.line++
		return nil
	case c == '\\' && t.at+1 < len(t.src) && t.src[t.at+1] == '\n':
		return errSyntax
	}
	t.current = &logical{first: t.line, last: t.line, indent: col}
	return nil
}

func (t *tokenizer) skipComment() {
	for t.at < len(t.src) && t.src[t.at] != '\n' {
		t.at++
	}
}

func (t *tokenizer) end() {
	if t.current != nil {
		t.statements = append(t.statements, *t.current)
		t.current = nil
	}
}

func (t *tokenizer) token(s string) {
	t.current.tokens = append(t.current.tokens, s)
	t.current.colon = s == ":"
	t.current.last = t.line
}

func (t *tokenizer) step() error {
	c := t.src[t.at]
	switch {
	case c == '\n':
		t.at++
		if t.depth == 0 {
			t.end()
		}
		t.line++
	case c == '#':
		t.skipComment()
	case c == '\\':
		if t.at+1 < len(t.src) && t.src[t.at+1] == '\n' {
			t.at += 2
			t.line++
		} else if t.at+2 < len(t.src) && t.src[t.at+1] == '\r' && t.src[t.at+2] == '\n' {
			t.at += 3
			t.line++
		} else {
			return errSyntax
		}
	case c == ' ' || c == '\t' || c == '\f' || c == '\r':
		t.at++
	case c == '"' || c == '\'':
		return t.str()
	case c == '_' || unicode.IsLetter(c):
		return t.name()
	case unicode.IsDigit(c):
		t.number()
	default:
		return t.punct(c)
	}
	return nil
}

func (t *tokenizer) name() error {
	start := t.at
	for t.at < len(t.src) && (t.src[t.at] == '_' || unicode.IsLetter(t.src[t.at]) || unicode.IsDigit(t.src[t.at]) ||
		unicode.In(t.src[t.at], unicode.Mn, unicode.Mc, unicode.Pc)) {
		t.at++
	}
	word := string(t.src[start:t.at])
	if t.at < len(t.src) && (t.src[t.at] == '"' || t.src[t.at] == '\'') && prefix(word) {
		return t.str()
	}
	t.token(word)
	return nil
}

func prefix(word string) bool {
	switch strings.ToLower(word) {
	case "r", "u", "b", "f", "br", "rb", "fr", "rf", "t", "tr", "rt":
		return true
	}
	return false
}

func (t *tokenizer) number() {
	for t.at < len(t.src) && (t.src[t.at] == '_' || t.src[t.at] == '.' || unicode.IsLetter(t.src[t.at]) ||
		unicode.IsDigit(t.src[t.at])) {
		t.at++
	}
	t.token("0")
}

func (t *tokenizer) punct(c rune) error {
	t.at++
	switch c {
	case '(', '[', '{':
		t.depth++
		t.open = append(t.open, c)
	case ')', ']', '}':
		if t.depth == 0 || t.open[len(t.open)-1] != opens[c] {
			return errSyntax
		}
		t.depth--
		t.open = t.open[:len(t.open)-1]
	}
	t.token(string(c))
	return nil
}

// str skips one string literal, triple-quoted or not. A backslash skips the next character in every kind of
// literal, raw ones too, which is how Python's tokenizer finds their end.
func (t *tokenizer) str() error {
	quote := t.src[t.at]
	triple := t.at+2 < len(t.src) && t.src[t.at+1] == quote && t.src[t.at+2] == quote
	if triple {
		t.at += 3
	} else {
		t.at++
	}
	for t.at < len(t.src) {
		c := t.src[t.at]
		switch {
		case c == '\\':
			if t.at+1 < len(t.src) && t.src[t.at+1] == '\n' {
				t.line++
			}
			t.at += 2
			continue
		case c == '\n':
			if !triple {
				return errSyntax
			}
			t.line++
		case c == quote && !triple:
			t.at++
			t.token("STR")
			return nil
		case c == quote && t.at+2 < len(t.src) && t.src[t.at+1] == quote && t.src[t.at+2] == quote:
			t.at += 3
			t.token("STR")
			return nil
		}
		t.at++
	}
	return errSyntax
}
