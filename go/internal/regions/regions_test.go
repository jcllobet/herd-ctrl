package regions

import (
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func ptr(s string) *string { return &s }

func TestOwnersFollowDefsClassesAndDecorators(t *testing.T) {
	cases := []struct {
		name, source string
		owner        []string
	}{
		{"a function and the module around it", "import os\n\n\ndef deliver(x):\n    return x\n\nY = 1\n",
			[]string{Module, Module, Module, "deliver", "deliver", Module, Module}},
		{"a method", "class Cart:\n    def total(self):\n        return 1\n",
			[]string{"Cart", "Cart.total", "Cart.total"}},
		{"decorators open the region", "@app.route('/x')\n@cached\ndef view():\n    pass\n",
			[]string{"view", "view", "view", "view"}},
		{"async def", "async def fetch(url):\n    await go(url)\n", []string{"fetch", "fetch"}},
		{"a nested def", "def outer():\n    def inner():\n        return 1\n    return inner\n",
			[]string{"outer", "outer.inner", "outer.inner", "outer"}},
		{"a multi-line signature", "def f(\n    a,\n    b,\n):\n    return a\n", []string{"f", "f", "f", "f", "f"}},
		{"def inside strings and comments", "x = 'def nope():'\n# def nope2():\ns = \"\"\"\ndef nope3():\n\"\"\"\n",
			[]string{Module, Module, Module, Module, Module}},
		{"a trailing comment and blank lines stay outside", "def f():\n    return 1\n    # done\n\nz = 2\n",
			[]string{"f", "f", Module, Module, Module}},
		{"a body ending in a multi-line string", "def f():\n    return '''a\nb'''\nz = 1\n",
			[]string{"f", "f", "f", Module}},
		{"a one-line def", "def f(): return 1\nz = 1\n", []string{"f", Module}},
		{"a def inside an if at module level", "if True:\n    def f():\n        pass\n",
			[]string{Module, "f", "f"}},
		{"brackets carry a statement over lines", "def f():\n    return g(1,\n2)\nz = 1\n",
			[]string{"f", "f", "f", Module}},
		{"a backslash continuation", "def f():\n    x = 1 + \\\n2\nz = 1\n", []string{"f", "f", "f", Module}},
		{"crlf line endings", "def f():\r\n    return 1\r\n", []string{"f", "f"}},
		{"a non-ascii name", "def café():\n    return 1\n", []string{"café", "café"}},
		{"a string prefix", "def f():\n    return rb'\\'' + f\"{x['a']}\"\nz = 1\n", []string{"f", "f", Module}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			p, err := parse(c.source)
			if err != nil {
				t.Fatal(err)
			}
			if !reflect.DeepEqual(p.owner, c.owner) {
				t.Fatalf("owners %q, want %q", p.owner, c.owner)
			}
		})
	}
}

func TestSourceThatDoesNotParseIsTheWholeFile(t *testing.T) {
	for _, source := range []string{"def f(:\n    pass\n", "x = (1,\n", "s = 'open\n", "def 1():\n    pass\n",
		"x = 1\n    y = 2\n", "if x:\ny = 1\n", "a\rb\n", "x = 1\x00\n", "s = '''never closed\n", "def f():\n"} {
		if got := Regions("a.py", ptr("x = 0\n"), ptr(source)); !reflect.DeepEqual(got, []string{WholeFile}) {
			t.Errorf("%q: %v", source, got)
		}
	}
}

func TestRegionsOfAChange(t *testing.T) {
	source := "def refund(amount):\n    return amount\n\n\ndef export(rows):\n    return rows\n\n\ndef helper():\n    return 1\n"
	cases := []struct {
		name          string
		before, after *string
		file          string
		want          []string
	}{
		{"no change", ptr(source), ptr(source), "a.py", []string{}},
		{"a new file", nil, ptr(source), "a.py", []string{WholeFile}},
		{"a deleted file", ptr(source), nil, "a.py", []string{WholeFile}},
		{"a file that is not python", ptr("a\n"), ptr("b\n"), "a.md", []string{WholeFile}},
		{"one body", ptr(source), ptr(strings.Replace(source, "return rows", "return list(rows)", 1)), "a.py",
			[]string{"export"}},
		{"a line appended after the last function", ptr(source), ptr(source + "z = 1\n"), "a.py",
			[]string{Module, "helper"}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := Regions(c.file, c.before, c.after); !reflect.DeepEqual(got, c.want) {
				t.Fatalf("got %v, want %v", got, c.want)
			}
		})
	}
}

const totals = "import os\n\n\ndef total(items):\n    s = 0\n    for i in items:\n        s += i\n    return s\n\n\n" +
	"def median(items):\n    items = sorted(items)\n    return items[len(items) // 2]\n\n\n" +
	"def mean(items):\n    return total(items) / len(items)\n"

var (
	total  = totals[strings.Index(totals, "def total"):strings.Index(totals, "def median")]
	median = totals[strings.Index(totals, "def median"):strings.Index(totals, "def mean")]
	extra  = "\n\ndef extra():\n    return 0\n"
)

func change(old, updated string) func(string) string {
	return func(text string) string { return strings.ReplaceAll(text, old, updated) }
}

func git(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
}

func rebaseConflicts(t *testing.T, mine, theirs string) bool {
	dir := t.TempDir()
	git(t, dir, "init", "-q", "-b", "main")
	git(t, dir, "config", "user.name", "Jesus")
	git(t, dir, "config", "user.email", "jesus@example.com")
	for _, step := range []struct{ branch, text string }{{"main", totals}, {"mine", mine}, {"theirs", theirs}} {
		if step.branch != "main" {
			git(t, dir, "checkout", "-q", "-b", step.branch, "main")
		}
		os.WriteFile(filepath.Join(dir, "totals.py"), []byte(step.text), 0o644)
		git(t, dir, "add", "totals.py")
		git(t, dir, "commit", "-q", "-m", step.branch)
	}
	cmd := exec.Command("git", "rebase", "-q", "mine")
	cmd.Dir = dir
	return cmd.Run() != nil
}

// The reference's test_two_edits_claim_overlapping_regions_whenever_git_conflicts_on_them: two edits claim
// overlapping regions whenever git conflicts on them, and the rows below show where they claim more.
func TestTwoEditsClaimOverlappingRegionsWheneverGitConflictsOnThem(t *testing.T) {
	rows := []struct {
		name                   string
		mine, theirs           func(string) string
		conflicts, overlapping bool
	}{
		{"a function moved to the end by a rewrite", change("s += i", "s += 2 * i"),
			func(s string) string {
				return strings.Replace(s, total, "", 1) + "\n\n" + strings.TrimRight(total, "\n") + "\n"
			}, true, true},
		{"the file rewritten with CRLF line endings", change("sorted(items)", "sorted(set(items))"), change("\n", "\r\n"), true, true},
		{"a function re-indented", change("s += i", "s += 2 * i"), change("        s += i", "        s = s + i"), true, true},
		{"a blank line removed above a function, and its first line", change("import os\n\n", "import os\n"),
			change("def total(items)", "def total(items, start=0)"), true, true},
		{"a function renamed", change("    s = 0\n", "    s = 0.0\n"), change("def total", "def sum_of"), true, true},
		{"a function deleted", change("sorted(items)", "sorted(set(items))"), change(median, ""), true, true},
		{"the last function's last line and a function appended", change("/ len(items)", "/ max(1, len(items))"),
			func(s string) string { return s + extra }, true, true},
		{"two functions appended", func(s string) string { return s + extra },
			func(s string) string { return s + strings.ReplaceAll(extra, "extra", "other") }, true, true},
		{"two functions' bodies", change("s += i", "s += 2 * i"), change("sorted(items)", "sorted(set(items))"), false, false},
		{"an import and a function's body", change("import os", "import os\nimport sys"),
			change("sorted(items)", "sorted(set(items))"), false, false},
		{"one function's last line and the next one's name", change("    return s\n", "    return int(s)\n"),
			change("def median", "def middle"), false, false},
		{"two functions swapped and a third one's body", change(total+median, median+total),
			change("/ len(items)", "/ max(1, len(items))"), false, true},
		{"a function added between two, and the first one's last line", change("    return s\n", "    return int(s)\n"),
			change("def median", "def extra():\n    return 0\n\n\ndef median"), false, true},
	}
	for _, r := range rows {
		t.Run(r.name, func(t *testing.T) {
			ours, other := r.mine(totals), r.theirs(totals)
			a, b := Regions("totals.py", ptr(totals), ptr(ours)), Regions("totals.py", ptr(totals), ptr(other))
			overlap := false
			for _, x := range a {
				for _, y := range b {
					overlap = overlap || Overlaps(x, y)
				}
			}
			if got := rebaseConflicts(t, ours, other); got != r.conflicts || overlap != r.overlapping {
				t.Fatalf("conflicts %v overlap %v, want %v %v (%v / %v)", got, overlap, r.conflicts, r.overlapping, a, b)
			}
		})
	}
}

func TestContractNames(t *testing.T) {
	for region, ok := range map[string]bool{"*": true, "<module>": true, "Cart.total": true, "café": true,
		"1x": false, "a..b": false, "": false, strings.Repeat("a", 201): false} {
		if IsRegion(region) != ok {
			t.Errorf("IsRegion(%q) != %v", region, ok)
		}
	}
	for file, ok := range map[string]bool{"src/a.py": true, "/etc": false, "../x": false, "a/./b": false, "a\\b": false} {
		if IsFile(file) != ok {
			t.Errorf("IsFile(%q) != %v", file, ok)
		}
	}
	if !Overlaps("Cart", "Cart.total") || Overlaps("Cart", "Cartography") || !Overlaps("*", "x") {
		t.Fatal("overlaps")
	}
}
