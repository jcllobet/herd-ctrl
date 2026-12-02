package daemon

import (
	"fmt"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
)

// BenchmarkFlush is what every hook can wait behind: Flush marks the state clean and marshals it while it holds
// st.mu, and the work goroutine marks it dirty again on every tick.
func BenchmarkFlush(b *testing.B) {
	st, err := newState("jesus", b.TempDir())
	if err != nil {
		b.Fatal(err)
	}
	blobs := make([]string, 20_000)
	ignored := make([]string, 2_000)
	for i := range blobs {
		blobs[i] = fmt.Sprintf("src/pkg_%d/file_%d.py\x00%064x", i/100, i, i)
	}
	for i := range ignored {
		ignored[i] = fmt.Sprintf("build/out_%d/", i)
	}
	s, _ := st.Session("claude-code", adapters.Identity{SessionID: "s-1", Cwd: "/repo"}, 0)
	st.KeepClaim(s, "t_1", &Held{Claim: "c1", Root: "/repo",
		Baseline: &Baseline{Base: "abc", Prints: map[string]string{"a.py": "x"}, Ignored: ignored, Blobs: blobs}})
	for i := 0; i < 8; i++ {
		st.Tell(s, fmt.Sprintf("m_%d", i), "t_1", "a notice about the task", 0, "", "")
	}
	st.Flush()
	for b.Loop() {
		st.mu.Lock()
		st.dirty = true
		st.mu.Unlock()
		if err := st.Flush(); err != nil {
			b.Fatal(err)
		}
	}
}
