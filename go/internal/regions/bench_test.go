package regions

import (
	"fmt"
	"strings"
	"testing"
)

// generated is a Python file of n functions, with function edit changed, as a generator writes one.
func generated(n, edit int) string {
	var b strings.Builder
	for i := 0; i < n; i++ {
		value := i
		if i == edit {
			value = -1
		}
		fmt.Fprintf(&b, "def f%d(x):\n    y = x + %d\n\n    return y\n\n\n", i, value)
	}
	return b.String()
}

// BenchmarkRegions is the edit hook's own work: one function changed in a file of 6 lines per function. It runs
// inside PreToolUse, so the whole call has about a second before Claude Code gives up on the hook.
func BenchmarkRegions(b *testing.B) {
	for _, defs := range []int{100, 500, 1000, 2000} {
		before, after := generated(defs, -1), generated(defs, defs/2)
		b.Run(fmt.Sprintf("%dlines", defs*6), func(b *testing.B) {
			for b.Loop() {
				if got := Regions("a.py", &before, &after); len(got) != 1 {
					b.Fatalf("regions %v", got)
				}
			}
		})
	}
}
