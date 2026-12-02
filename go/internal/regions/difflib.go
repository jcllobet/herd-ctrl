package regions

import "sort"

// opcode is one step of Python's difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes(): tag is
// 'e'qual, 'r'eplace, 'd'elete or 'i'nsert. The regions a diff touches must match the reference's exactly, so
// this follows difflib step for step rather than using another diff.
type opcode struct {
	tag            byte
	i1, i2, j1, j2 int
}

type match struct{ i, j, size int }

// matcher compares the two files as interned line numbers: a line is an index into b2j, which lists where that
// line sits in b. j2len and spent are difflib's per-row table, kept as slices over b and reused, since a file
// of n lines would otherwise allocate n maps.
type matcher struct {
	a, b           []int32
	b2j            [][]int32
	j2len, next    []int32
	jSpent, nSpent []int32
}

func (m *matcher) longest(alo, ahi, blo, bhi int) match {
	besti, bestj, bestsize := alo, blo, 0
	j2len, next, spent, nextSpent := m.j2len, m.next, m.jSpent[:0], m.nSpent[:0]
	for i := alo; i < ahi; i++ {
		for _, j := range nextSpent {
			next[j] = 0
		}
		nextSpent = nextSpent[:0]
		js := m.b2j[m.a[i]]
		for k := from(js, blo); k < len(js); k++ {
			j := int(js[k])
			if j >= bhi {
				break
			}
			n := j2len[j] + 1
			next[j+1] = n
			nextSpent = append(nextSpent, int32(j+1))
			if int(n) > bestsize {
				besti, bestj, bestsize = i-int(n)+1, j-int(n)+1, int(n)
			}
		}
		j2len, next, spent, nextSpent = next, j2len, nextSpent, spent
	}
	for _, j := range spent {
		j2len[j] = 0
	}
	for _, j := range nextSpent {
		next[j] = 0
	}
	for besti > alo && bestj > blo && m.a[besti-1] == m.b[bestj-1] {
		besti, bestj, bestsize = besti-1, bestj-1, bestsize+1
	}
	for besti+bestsize < ahi && bestj+bestsize < bhi && m.a[besti+bestsize] == m.b[bestj+bestsize] {
		bestsize++
	}
	return match{besti, bestj, bestsize}
}

// from is the first index of js at or after blo, so a line b repeats often costs only the part of its list
// that this window can match.
func from(js []int32, blo int) int {
	lo, hi := 0, len(js)
	for lo < hi {
		mid := int(uint(lo+hi) >> 1)
		if int(js[mid]) < blo {
			lo = mid + 1
		} else {
			hi = mid
		}
	}
	return lo
}

func (m *matcher) blocks() []match {
	type span struct{ alo, ahi, blo, bhi int }
	queue := []span{{0, len(m.a), 0, len(m.b)}}
	var found []match
	for len(queue) > 0 {
		s := queue[len(queue)-1]
		queue = queue[:len(queue)-1]
		x := m.longest(s.alo, s.ahi, s.blo, s.bhi)
		if x.size == 0 {
			continue
		}
		found = append(found, x)
		if s.alo < x.i && s.blo < x.j {
			queue = append(queue, span{s.alo, x.i, s.blo, x.j})
		}
		if x.i+x.size < s.ahi && x.j+x.size < s.bhi {
			queue = append(queue, span{x.i + x.size, s.ahi, x.j + x.size, s.bhi})
		}
	}
	sort.Slice(found, func(p, q int) bool {
		if found[p].i != found[q].i {
			return found[p].i < found[q].i
		}
		if found[p].j != found[q].j {
			return found[p].j < found[q].j
		}
		return found[p].size < found[q].size
	})
	var joined []match
	cur := match{}
	for _, x := range found {
		if cur.i+cur.size == x.i && cur.j+cur.size == x.j {
			cur.size += x.size
			continue
		}
		if cur.size > 0 {
			joined = append(joined, cur)
		}
		cur = x
	}
	if cur.size > 0 {
		joined = append(joined, cur)
	}
	return append(joined, match{len(m.a), len(m.b), 0})
}

// newMatcher interns both files' lines. A line of a that b does not have gets the empty bucket 0, so the row
// loop needs no test for it.
func newMatcher(a, b []string) *matcher {
	lines := make(map[string]int32, len(b)+1)
	m := &matcher{a: make([]int32, len(a)), b: make([]int32, len(b)), b2j: [][]int32{nil}}
	for j, line := range b {
		id, ok := lines[line]
		if !ok {
			id = int32(len(m.b2j))
			lines[line] = id
			m.b2j = append(m.b2j, nil)
		}
		m.b[j] = id
		m.b2j[id] = append(m.b2j[id], int32(j))
	}
	for i, line := range a {
		m.a[i] = lines[line]
	}
	m.j2len, m.next = make([]int32, len(b)+1), make([]int32, len(b)+1)
	m.jSpent, m.nSpent = make([]int32, 0, len(b)+1), make([]int32, 0, len(b)+1)
	return m
}

func opcodes(a, b []string) []opcode {
	m := newMatcher(a, b)
	var out []opcode
	i, j := 0, 0
	for _, x := range m.blocks() {
		var tag byte
		switch {
		case i < x.i && j < x.j:
			tag = 'r'
		case i < x.i:
			tag = 'd'
		case j < x.j:
			tag = 'i'
		}
		if tag != 0 {
			out = append(out, opcode{tag, i, x.i, j, x.j})
		}
		i, j = x.i+x.size, x.j+x.size
		if x.size > 0 {
			out = append(out, opcode{'e', x.i, i, x.j, j})
		}
	}
	return out
}
