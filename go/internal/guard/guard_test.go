package guard

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const source = "def refund(amount):\n    return amount\n\n\ndef export(rows):\n    return rows\n\n\ndef helper():\n    return 1\n"

func many() string {
	var b strings.Builder
	for i := 0; i < 51; i++ {
		b.WriteString("def f" + string(rune('0'+i/10)) + string(rune('0'+i%10)) + "():\n    return 1\n\n\n")
	}
	return b.String()
}

// The reference's test_an_edit_claims_the_parts_of_the_file_it_changes.
func TestAnEditClaimsThePartsOfTheFileItChanges(t *testing.T) {
	root := Realpath(t.TempDir())
	files := map[string]string{"a.py": source, "cart.py": "class Cart:\n    def total(self):\n        return 1\n\n    def tax(self):\n        return 2\n",
		"parse.py": "@overload\ndef parse(x: int) -> int: ...\n@overload\ndef parse(x: str) -> str: ...\ndef parse(x):\n    return x\n",
		"many.py":  many(), "notes.md": "one\n", "cafe.py": "def café():\n    return 1\n"}
	for name, text := range files {
		os.WriteFile(filepath.Join(root, name), []byte(text), 0o644)
	}
	cases := []struct {
		name, file, old, updated string
		want                     Wanted
	}{
		{"a function's body", "a.py", "    return amount\n", "    return -amount\n", Wanted{"a.py": {"refund"}}},
		{"a method", "cart.py", "        return 1\n", "        return 3\n", Wanted{"cart.py": {"Cart.total"}}},
		{"an import", "a.py", "def refund", "import os\n\n\ndef refund", Wanted{"a.py": {"<module>", "refund"}}},
		{"a new function", "a.py", "def helper():\n    return 1\n", "def helper():\n    return 1\n\n\ndef new():\n    return 2\n",
			Wanted{"a.py": {"<module>", "helper", "new"}}},
		{"one of several defs of one name", "parse.py", "def parse(x: int) -> int", "def parse(x: float) -> float",
			Wanted{"parse.py": {"parse"}}},
		{"a file that is not Python", "notes.md", "one", "two", Wanted{"notes.md": {"*"}}},
		{"a name that is not ASCII", "cafe.py", "return 1", "return 2", Wanted{"cafe.py": {"café"}}},
		{"more parts than Pastor names", "many.py", "    return ", "    return -", Wanted{"many.py": {"*"}}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			found, err := EditRegions("Edit", map[string]any{"file_path": filepath.Join(root, c.file), "old_string": c.old,
				"new_string": c.updated, "replace_all": true}, root, root)
			if err != nil || !reflect.DeepEqual(found, c.want) {
				t.Fatalf("%v %v, want %v", found, err, c.want)
			}
		})
	}
	for _, c := range []struct {
		name, path string
		want       Wanted
	}{{"text it cannot match", "a.py", Wanted{"a.py": {"*"}}}, {"no file", "ghost.py", Wanted{}}} {
		t.Run(c.name, func(t *testing.T) {
			found, err := EditRegions("Edit", map[string]any{"file_path": filepath.Join(root, c.path), "old_string": "absent",
				"new_string": "x"}, root, root)
			if err != nil || !reflect.DeepEqual(found, c.want) {
				t.Fatalf("%v %v, want %v", found, err, c.want)
			}
		})
	}
	if _, err := os.Stat(filepath.Join(root, "A.PY")); err == nil {
		variant, _ := EditRegions("Write", map[string]any{"file_path": filepath.Join(root, "A.PY"), "content": ""}, root, root)
		if _, ok := variant["a.py"]; !ok || len(variant) != 1 {
			t.Fatalf("a case-folded name is the file on disk: %v", variant)
		}
	}
}

func TestEveryEditToolIsReplayedAndAReadIsNot(t *testing.T) {
	root := Realpath(t.TempDir())
	os.WriteFile(filepath.Join(root, "a.py"), []byte(source), 0o644)
	path := filepath.Join(root, "a.py")
	patch := "*** Begin Patch\n*** Update File: a.py\n@@ def export(rows):\n-    return rows\n+    return list(rows)\n*** Add File: b.py\n+x = 1\n*** End Patch\n"
	moved := "*** Begin Patch\n*** Update File: a.py\n*** Move to: c.py\n@@\n-    return 1\n+    return 2\n*** End Patch"
	cases := []struct {
		tool  string
		input map[string]any
		want  Wanted
	}{
		{"MultiEdit", map[string]any{"file_path": path, "edits": []any{
			map[string]any{"old_string": "return amount", "new_string": "return -amount"},
			map[string]any{"old_string": "return 1", "new_string": "return 2"}}}, Wanted{"a.py": {"helper", "refund"}}},
		{"Write", map[string]any{"file_path": filepath.Join(root, "new.py"), "content": "x = 1\n"}, Wanted{"new.py": {"*"}}},
		{"NotebookEdit", map[string]any{"notebook_path": filepath.Join(root, "n.ipynb")}, Wanted{"n.ipynb": {"*"}}},
		{"apply_patch", map[string]any{"input": patch}, Wanted{"a.py": {"export"}, "b.py": {"*"}}},
		{"apply_patch", map[string]any{"command": moved}, Wanted{"a.py": {"*"}, "c.py": {"*"}}},
		{"apply_patch", map[string]any{"input": "no envelope"}, Wanted{}},
		{"Write", map[string]any{"file_path": "/elsewhere/x.py", "content": "x"}, Wanted{}},
		{"Read", map[string]any{"file_path": path}, Wanted{}},
	}
	for _, c := range cases {
		found, err := EditRegions(c.tool, c.input, root, root)
		if err != nil || !reflect.DeepEqual(found, c.want) {
			t.Errorf("%s %v: %v %v, want %v", c.tool, c.input, found, err, c.want)
		}
	}
	if IsEdit("Read") || IsEdit("Bash") || !IsEdit("apply_patch") {
		t.Fatal("IsEdit")
	}
}
