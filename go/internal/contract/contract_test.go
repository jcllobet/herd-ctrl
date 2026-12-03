package contract

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/spec"
)

// Every fixture from the reference: valid values pass, invalid ones fail at the path the reference names.
func TestFixtures(t *testing.T) {
	entries, _ := spec.FS.ReadDir("fixtures")
	if len(entries) == 0 {
		t.Fatal("no fixtures")
	}
	for _, e := range entries {
		name := strings.TrimSuffix(e.Name(), ".json")
		raw, _ := spec.FS.ReadFile("fixtures/" + e.Name())
		var f struct {
			Valid   []json.RawMessage `json:"valid"`
			Invalid []struct {
				Path  string          `json:"path"`
				Value json.RawMessage `json:"value"`
			} `json:"invalid"`
		}
		if err := json.Unmarshal(raw, &f); err != nil {
			t.Fatalf("%s: %v", e.Name(), err)
		}
		for i, v := range f.Valid {
			if err := Parse(name, v, nil); err != nil {
				t.Errorf("%s valid[%d]: %v", name, i, err)
			}
		}
		for i, bad := range f.Invalid {
			err := Parse(name, bad.Value, nil)
			var pe *platform.Error
			if !errors.As(err, &pe) {
				t.Errorf("%s invalid[%d]: accepted", name, i)
				continue
			}
			if !strings.HasPrefix(pe.Message, bad.Path+":") {
				t.Errorf("%s invalid[%d]: want path %s, got %q", name, i, bad.Path, pe.Message)
			}
		}
	}
}
