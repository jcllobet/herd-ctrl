package install

import (
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/client"
)

// Check is one line of pastor doctor: what it looked at, whether it is right, and how to fix it when not.
type Check struct {
	Name, Detail, Fix string
	OK, Skipped       bool
}

type doctor struct {
	binary, dir, home, daemonURL, key string
	checks                            []Check
	status                            map[string]any
	hub                               map[string]any
	root                              string
}

func (d *doctor) pass(name, detail string) {
	d.checks = append(d.checks, Check{Name: name, Detail: detail, OK: true})
}

func (d *doctor) fail(name, detail, fix string) {
	d.checks = append(d.checks, Check{Name: name, Detail: detail, Fix: fix})
}

func (d *doctor) skip(name, why string) {
	d.checks = append(d.checks, Check{Name: name, Detail: why, Skipped: true})
}

// Doctor checks this laptop's Pastor setup from dir, prints one line per check with the fix for each failure,
// and returns the exit code: 0 when every check passed.
func Doctor(binary, dir string, out io.Writer) int {
	d := &doctor{binary: binary, dir: dir, home: client.Home(), daemonURL: client.DaemonURL("")}
	d.key = client.KeyPath(d.home)
	d.onPath()
	d.daemon()
	d.hubLink()
	d.git()
	d.access()
	d.project()
	failed := 0
	for _, c := range d.checks {
		switch {
		case c.OK:
			fmt.Fprintf(out, "ok    %s: %s\n", c.Name, c.Detail)
		case c.Skipped:
			fmt.Fprintf(out, "skip  %s: %s\n", c.Name, c.Detail)
		default:
			failed++
			fmt.Fprintf(out, "FAIL  %s: %s\n      fix: %s\n", c.Name, c.Detail, c.Fix)
		}
	}
	if failed > 0 {
		fmt.Fprintf(out, "\n%d check(s) failed. Fix the first one and run pastor doctor again.\n", failed)
		return 1
	}
	fmt.Fprintln(out, "\nEverything is set. Start a session in this project and Pastor will connect it.")
	return 0
}

func same(a, b string) bool {
	ia, err1 := os.Stat(a)
	ib, err2 := os.Stat(b)
	return err1 == nil && err2 == nil && os.SameFile(ia, ib)
}

func (d *doctor) onPath() {
	found, err := exec.LookPath("pastor")
	switch {
	case err != nil:
		d.fail("pastor on PATH", "no pastor on your PATH, so a terminal cannot run it",
			fmt.Sprintf("add its folder to PATH in your shell profile: export PATH=\"%s:$PATH\"", filepath.Dir(d.binary)))
	case !same(found, d.binary):
		d.fail("pastor on PATH", fmt.Sprintf("PATH finds %s, not this pastor (%s)", found, d.binary),
			fmt.Sprintf("remove the other one, or put %s first on PATH", filepath.Dir(d.binary)))
	default:
		d.pass("pastor on PATH", found)
	}
}

func (d *doctor) daemon() {
	status, raw, err := client.Call(d.daemonURL, "GET", "/status", nil, client.ReadKey(d.key), 2*time.Second)
	switch {
	case err != nil:
		d.fail("daemon running", "no Pastor daemon answers at "+d.daemonURL,
			"start it in a terminal you keep open: pastor daemon --hub HUB_URL --owner YOUR_NAME --token-file YOUR_TOKENS.json")
	case status == 401:
		d.fail("daemon running", "the daemon at "+d.daemonURL+" refused the key in "+d.key,
			"the daemon runs with another PASTOR_HOME; run pastor doctor with that PASTOR_HOME, or restart the daemon")
	case status != 200:
		d.fail("daemon running", fmt.Sprintf("the daemon at %s answered %d", d.daemonURL, status), "restart it: pastor daemon stop, then pastor daemon ...")
	default:
		json.Unmarshal(raw, &d.status)
		d.pass("daemon running", fmt.Sprintf("%s, owner %v", d.daemonURL, d.status["owner"]))
	}
}

func (d *doctor) hubLink() {
	if d.status == nil {
		d.skip("hub reachable", "needs the daemon")
		d.skip("owner token", "needs the daemon")
		d.skip("membership", "needs the daemon")
		return
	}
	d.root = git(d.dir, "rev-parse", "--show-toplevel")
	body, _ := json.Marshal(map[string]string{"root": d.root})
	status, raw, err := client.Call(d.daemonURL, "POST", "/doctor", body, client.ReadKey(d.key), 15*time.Second)
	if err != nil || status != 200 {
		d.fail("hub reachable", "the daemon could not check its hub", "update pastor so the daemon and this command match, then restart the daemon")
		return
	}
	json.Unmarshal(raw, &d.hub)
	hub, owner := fmt.Sprint(d.hub["hub"]), fmt.Sprint(d.hub["owner"])
	if d.hub["hub_reachable"] != true {
		d.fail("hub reachable", fmt.Sprintf("the daemon cannot reach %s (%v)", hub, d.hub["error"]),
			"check that pastor serve runs there and the URL is right, then restart the daemon with --hub URL")
		d.skip("owner token", "needs the hub")
		d.skip("membership", "needs the hub")
		return
	}
	d.pass("hub reachable", hub)
	if d.hub["token_valid"] != true {
		d.fail("owner token", fmt.Sprintf("the hub refused %s's token (%v)", owner, d.hub["error"]),
			"get a fresh token from a member (pastor join "+owner+" ... --out FILE) and restart the daemon with --token-file FILE")
		d.skip("membership", "needs a valid token")
		return
	}
	d.pass("owner token", "the hub knows "+owner)
	if d.hub["member"] != "member" {
		d.fail("membership", fmt.Sprintf("%s is %v in this network, not a member", owner, orNone(d.hub["member"])),
			"ask a member to run: pastor invite "+owner+" and pastor join "+owner)
		return
	}
	d.pass("membership", owner+" is a member")
}

func orNone(v any) any {
	if v == nil {
		return "unknown"
	}
	return v
}

func (d *doctor) git() {
	if d.root == "" {
		d.root = git(d.dir, "rev-parse", "--show-toplevel")
	}
	if d.root == "" {
		d.fail("git checkout", d.dir+" is not inside a git checkout", "run pastor doctor in your project's folder")
		d.skip("git remote", "needs a git checkout")
		return
	}
	d.pass("git checkout", d.root)
	origin := git(d.root, "remote", "get-url", "origin")
	if origin == "" {
		d.fail("git remote", "the project has no origin remote, which Pastor uses to name the repository",
			"git remote add origin <the repository's URL>")
		return
	}
	if git(d.root, "rev-parse", "--verify", "-q", "refs/remotes/origin/main") == "" {
		d.fail("git remote", "origin/main is unknown here, so Pastor cannot tell what is on main",
			"git fetch origin (when the remote is empty, push main first: git push -u origin main)")
		return
	}
	d.pass("git remote", "origin "+origin+", origin/main known")
}

func (d *doctor) access() {
	if d.hub == nil || d.hub["member"] != "member" {
		d.skip("repository access", "needs a member's token")
		return
	}
	space, _ := d.hub["space"].(string)
	repos, _ := d.hub["repos"].([]any)
	for _, r := range repos {
		if r == "*" || r == space {
			d.pass("repository access", fmt.Sprintf("%v may work in %s", d.hub["owner"], space))
			return
		}
	}
	if space == "" {
		d.skip("repository access", "needs a git checkout")
		return
	}
	d.fail("repository access", fmt.Sprintf("%v has no access to %s (has %v)", d.hub["owner"], space, repos),
		fmt.Sprintf("ask a member to run: pastor access %v --repo %s", d.hub["owner"], space))
}

func (d *doctor) project() {
	dir := d.root
	if dir == "" {
		dir = d.dir
	}
	settings := filepath.Join(dir, ".claude", "settings.json")
	codexHooks := filepath.Join(CodexHome(), "hooks.json")
	claude, _ := read(settings)
	agents, _ := read(filepath.Join(dir, "AGENTS.md"))
	switch {
	case claude != nil && strings.Contains(*claude, " hook "):
		d.claudeProject(dir, *claude)
	case agents != nil && strings.Contains(*agents, heading):
		d.codexProject(codexHooks)
	default:
		d.fail("hooks installed", "this project has no Pastor hooks", "pastor install claude (or pastor install codex --yes) in "+dir)
	}
}

func (d *doctor) port() string {
	if u, err := url.Parse(d.daemonURL); err == nil {
		return u.Port()
	}
	return ""
}

// handlerProblem says what is wrong with one installed hook handler, or "".
func (d *doctor) handlerProblem(h *Object) string {
	command, _ := h.vals["command"].(string)
	target, _ := h.vals["url"].(string)
	if target != "" {
		u, err := url.Parse(target)
		if err != nil || u.Port() != d.port() {
			return fmt.Sprintf("an http hook posts to %s, not to the daemon at %s", target, d.daemonURL)
		}
		return ""
	}
	words := split(command)
	if len(words) == 0 || !same(words[0], d.binary) {
		return fmt.Sprintf("a hook runs %q, not this pastor (%s)", firstWord(words), d.binary)
	}
	for i, w := range words {
		if w == "--daemon" && i+1 < len(words) && strings.TrimRight(words[i+1], "/") != d.daemonURL {
			return fmt.Sprintf("a hook calls the daemon at %s, not %s", words[i+1], d.daemonURL)
		}
	}
	return ""
}

func firstWord(words []string) string {
	if len(words) == 0 {
		return ""
	}
	return words[0]
}

func (d *doctor) claudeProject(dir, text string) {
	settings := filepath.Join(dir, ".claude", "settings.json")
	reinstall := "run pastor install claude in " + dir + " again"
	o, err := jsonObject(&text, settings)
	if err != nil {
		d.fail("hooks installed", err.Error(), "fix the JSON, then "+reinstall)
		return
	}
	hooks, _ := objectAt(o, "hooks", settings)
	usesHTTP := false
	for _, event := range events((&Options{}).ClaudeHooks("http")) {
		ours := ourHandlers(hooks, event)
		if len(ours) == 0 {
			d.fail("hooks installed", "no Pastor hook for "+event+" in "+settings, reinstall)
			return
		}
		for _, h := range ours {
			if h.vals["type"] == "http" {
				usesHTTP = true
			}
			if problem := d.handlerProblem(h); problem != "" {
				d.fail("hooks installed", problem, reinstall)
				return
			}
		}
	}
	if usesHTTP {
		local, _ := read(filepath.Join(dir, ".claude", "settings.local.json"))
		lo, _ := jsonObject(local, "")
		var env *Object
		if lo != nil {
			env, _ = objectAt(lo, "env", "")
		}
		var have string
		if env != nil {
			have, _ = env.vals[keyEnv].(string)
		}
		if want := client.ReadKey(d.key); want == "" || have != want {
			d.fail("hooks installed", "the http hooks would send a key the daemon does not hold ("+keyEnv+" in .claude/settings.local.json)", reinstall)
			return
		}
	}
	d.pass("hooks installed", "Claude Code hooks in "+settings)
	mcp, _ := read(filepath.Join(dir, ".mcp.json"))
	mo, err := jsonObject(mcp, "")
	var server *Object
	if err == nil {
		servers, _ := objectAt(mo, "mcpServers", "")
		if servers != nil {
			v, _ := servers.Get("pastor")
			server, _ = v.(*Object)
		}
	}
	if server == nil {
		d.fail("MCP server installed", "no pastor server in "+filepath.Join(dir, ".mcp.json"), reinstall)
		return
	}
	command, _ := server.vals["command"].(string)
	if !same(command, d.binary) {
		d.fail("MCP server installed", fmt.Sprintf("the pastor server runs %q, not this pastor (%s)", command, d.binary), reinstall)
		return
	}
	d.pass("MCP server installed", "pastor in "+filepath.Join(dir, ".mcp.json"))
}

func (d *doctor) codexProject(path string) {
	reinstall := "run pastor install codex --yes in this project again"
	text, _ := read(path)
	o, err := jsonObject(text, path)
	if err != nil || text == nil {
		d.fail("hooks installed", "no Codex hooks in "+path, reinstall)
		return
	}
	hooks, _ := objectAt(o, "hooks", path)
	for _, event := range events((&Options{}).CodexHooks()) {
		ours := ourHandlers(hooks, event)
		if len(ours) == 0 {
			d.fail("hooks installed", "no Pastor hook for "+event+" in "+path, reinstall)
			return
		}
		for _, h := range ours {
			if problem := d.handlerProblem(h); problem != "" {
				d.fail("hooks installed", problem, reinstall)
				return
			}
		}
	}
	d.pass("hooks installed", "Codex hooks in "+path)
	config, _ := read(filepath.Join(CodexHome(), "config.toml"))
	if config == nil || !strings.Contains(*config, "[mcp_servers.pastor]") || !strings.Contains(*config, tomlValue(d.binary)) {
		d.fail("MCP server installed", "no [mcp_servers.pastor] running this pastor in "+filepath.Join(CodexHome(), "config.toml"), reinstall)
		return
	}
	d.pass("MCP server installed", "[mcp_servers.pastor] in "+filepath.Join(CodexHome(), "config.toml"))
}
