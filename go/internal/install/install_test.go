package install

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// Ports of test_installers.py, and pastor install --remove putting back every file byte for byte.

const (
	ownerSettings = `{
    "permissions": {"allow": ["Bash(ls)"]},
    "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/audit.sh"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
        "Notification": [{"hooks": [{"type": "command", "command": "~/bin/notify.sh"}]}]
    },
    "enabledMcpjsonServers": ["github"]
}`
	ownerServers    = `{"mcpServers": {"github": {"command": "gh-mcp", "args": ["--stdio"]}}}`
	ownerCodexHooks = `{"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/log.sh"}]}]}}`
	ownerConfig     = "model = \"gpt-5.6\"\n\n# servers I use\n[mcp_servers.github]\ncommand = \"gh-mcp\"\n" +
		"args = [\"--stdio\"]\n\n[profiles.fast]\nmodel = \"gpt-5.6-luna\"\n"
	key = "home/.pastor/daemon.key"
)

type sandbox struct {
	t                   *testing.T
	root, home, project string
	binary              string
}

func newSandbox(t *testing.T) *sandbox {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	s := &sandbox{t: t, root: root, home: filepath.Join(root, "home"), project: filepath.Join(root, "proj"),
		binary: filepath.Join(root, "bin", "pastor")}
	os.MkdirAll(s.home, 0o755)
	os.MkdirAll(s.project, 0o755)
	t.Setenv("HOME", s.home)
	t.Setenv("PASTOR_HOME", "")
	t.Setenv("PASTOR_DAEMON_PORT", "")
	t.Setenv("CODEX_HOME", "")
	t.Setenv("CLAUDE_CONFIG_DIR", "")
	t.Setenv("PASTOR_LOG", "off")
	return s
}

func (s *sandbox) options(args ...string) Options {
	var o Options
	fs := flag.NewFlagSet("install", flag.ContinueOnError)
	o.Flags("", fs)
	if err := fs.Parse(args); err != nil {
		s.t.Fatal(err)
	}
	o.Project, o.Home, o.Binary = s.project, filepath.Join(s.home, ".pastor"), s.binary
	return o
}

func (s *sandbox) run(target func(Options) error, args ...string) (string, string, error) {
	var out, notes bytes.Buffer
	o := s.options(args...)
	o.Out, o.Notes = &out, &notes
	err := target(o)
	return out.String(), notes.String(), err
}

func (s *sandbox) ok(target func(Options) error, args ...string) string {
	s.t.Helper()
	out, _, err := s.run(target, args...)
	if err != nil {
		s.t.Fatal(err)
	}
	return out
}

func (s *sandbox) put(relative, content string) string {
	path := filepath.Join(s.root, relative)
	os.MkdirAll(filepath.Dir(path), 0o755)
	os.WriteFile(path, []byte(content), 0o644)
	return path
}

func (s *sandbox) text(relative string) string {
	raw, err := os.ReadFile(filepath.Join(s.root, relative))
	if err != nil {
		s.t.Fatal(err)
	}
	return string(raw)
}

func (s *sandbox) json(relative string) map[string]any {
	var out map[string]any
	if err := json.Unmarshal([]byte(s.text(relative)), &out); err != nil {
		s.t.Fatal(err)
	}
	return out
}

// files maps every file under a folder of the sandbox to its mode and content hash.
func (s *sandbox) files(under string) map[string]string {
	found := map[string]string{}
	filepath.WalkDir(filepath.Join(s.root, under), func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		rel, _ := filepath.Rel(s.root, path)
		if d.IsDir() {
			found[rel+"/"] = "dir"
			return nil
		}
		raw, _ := os.ReadFile(path)
		info, _ := d.Info()
		h := sha256.Sum256(raw)
		found[rel] = fmt.Sprintf("%o %s", info.Mode().Perm(), hex.EncodeToString(h[:]))
		return nil
	})
	return found
}

func keysOf(m map[string]string) []string {
	var out []string
	for k := range m {
		if !strings.HasSuffix(k, "/") {
			out = append(out, k)
		}
	}
	sort.Strings(out)
	return out
}

func (s *sandbox) keyFile() string { return filepath.Join(s.home, ".pastor", "daemon.key") }

func handlers(groups any) []map[string]any {
	var out []map[string]any
	for _, g := range groups.([]any) {
		for _, h := range g.(map[string]any)["hooks"].([]any) {
			out = append(out, h.(map[string]any))
		}
	}
	return out
}

func pastorHandlers(groups any) []map[string]any {
	var out []map[string]any
	for _, h := range handlers(groups) {
		command, _ := h["command"].(string)
		url, _ := h["url"].(string)
		if strings.Contains(command, " hook ") || strings.Contains(url, "/hook/") {
			out = append(out, h)
		}
	}
	return out
}

func (s *sandbox) command(kind, url, harness string) []string {
	return []string{s.binary, "hook", kind, "--daemon", url, "--harness", harness, "--key-file", s.keyFile()}
}

func words(h map[string]any) []string { return split(h["command"].(string)) }

func refused(t *testing.T, err error) *platform.Error {
	t.Helper()
	var pe *platform.Error
	if !errors.As(err, &pe) || pe.Code != "invalid_input" {
		t.Fatalf("not an invalid_input refusal: %v", err)
	}
	return pe
}

func TestHooksMCPServerAndSectionPointAtTheDaemonPort(t *testing.T) {
	s := newSandbox(t)
	s.ok(ClaudeCode, "--daemon-port", "9123", "--hooks", "command")
	url := "http://127.0.0.1:9123"
	hooks := s.json("proj/.claude/settings.json")["hooks"].(map[string]any)
	for _, event := range []string{"SessionStart", "UserPromptSubmit", "SessionEnd"} {
		got := pastorHandlers(hooks[event])
		if len(got) != 1 || !reflect.DeepEqual(words(got[0]), s.command("session", url, Claude)) {
			t.Fatalf("%s: %v", event, got)
		}
	}
	for event, kind := range map[string]string{"PreToolUse": "pre", "PostToolUse": "post"} {
		groups := hooks[event].([]any)
		group := groups[0].(map[string]any)
		h := handlers(groups)
		if len(groups) != 1 || group["matcher"] != "*" || len(h) != 1 || !reflect.DeepEqual(words(h[0]), s.command(kind, url, Claude)) || h[0]["timeout"] != 2.0 {
			t.Fatalf("%s: %v", event, groups)
		}
	}
	stop := pastorHandlers(hooks["Stop"])
	if len(stop) != 1 || !reflect.DeepEqual(words(stop[0]), s.command("rewake", url, Claude)) ||
		stop[0]["async"] != true || stop[0]["asyncRewake"] != true || stop[0]["timeout"] != 86400.0 {
		t.Fatalf("Stop: %v", stop)
	}
	failure := pastorHandlers(hooks["StopFailure"])
	if len(failure) != 2 || !reflect.DeepEqual(failure[0], pastorHandlers(hooks["SessionStart"])[0]) || !reflect.DeepEqual(failure[1], stop[0]) {
		t.Fatalf("StopFailure: %v", failure)
	}
	server := s.json("proj/.mcp.json")["mcpServers"].(map[string]any)["pastor"].(map[string]any)
	wantArgs := []any{"mcp", "--daemon", url, "--harness", "claude-code", "--key-file", s.keyFile()}
	if server["command"] != s.binary || !reflect.DeepEqual(server["args"], wantArgs) {
		t.Fatalf("server %v", server)
	}
	section := s.text("proj/CLAUDE.md")
	if strings.Count(section, "## Pastor") != 1 {
		t.Fatalf("section %q", section)
	}
	for _, promise := range []string{"another person's agent", "pastor_send(in_reply_to=", "secrets", "signature"} {
		if !strings.Contains(section, promise) {
			t.Errorf("the section lacks %q", promise)
		}
	}
	if files := keysOf(s.files("home")); !reflect.DeepEqual(files, []string{key, "home/.pastor/installed.json"}) {
		t.Fatalf("home %v", files)
	}
	for range 2 {
		s.ok(ClaudeCode, "--daemon-port", "9123", "--hooks", "command", "--allow-resume", "--no-answers")
		for _, list := range []string{"resume.json", "answers-off.json"} {
			var got []string
			json.Unmarshal([]byte(s.text("home/.pastor/"+list)), &got)
			if !reflect.DeepEqual(got, []string{s.project}) {
				t.Fatalf("%s %v", list, got)
			}
		}
	}
}

func TestByDefaultTheToolHooksAreHTTPWithTheKeyFromAnAllowedVariable(t *testing.T) {
	s := newSandbox(t)
	exec.Command("git", "init", "-q", s.project).Run()
	s.ok(ClaudeCode, "--daemon-port", "9123")
	hooks := s.json("proj/.claude/settings.json")["hooks"].(map[string]any)
	for event, route := range map[string]string{"PreToolUse": "/hook/pre-tool", "PostToolUse": "/hook/post-tool"} {
		h := handlers(hooks[event])
		want := map[string]any{"type": "http", "url": "http://127.0.0.1:9123" + route + "?harness=claude-code", "timeout": 2.0,
			"headers": map[string]any{client.KeyHeader: "$PASTOR_DAEMON_KEY"}, "allowedEnvVars": []any{"PASTOR_DAEMON_KEY"}}
		if len(h) != 1 || !reflect.DeepEqual(h[0], want) {
			t.Fatalf("%s: %v", event, h)
		}
	}
	local := s.json("proj/.claude/settings.local.json")
	if local["env"].(map[string]any)["PASTOR_DAEMON_KEY"] != client.ReadKey(s.keyFile()) {
		t.Fatalf("settings.local.json %v", local)
	}
	if info, _ := os.Stat(filepath.Join(s.project, ".claude", "settings.local.json")); info.Mode().Perm() != 0o600 {
		t.Fatalf("settings.local.json is %o", info.Mode().Perm())
	}
	if err := exec.Command("git", "-C", s.project, "check-ignore", "-q", ".claude/settings.local.json").Run(); err != nil {
		t.Fatal("git does not ignore settings.local.json")
	}
	status, _ := exec.Command("git", "-C", s.project, "status", "--porcelain").Output()
	if strings.Contains(string(status), "settings.local") {
		t.Fatalf("git status %s", status)
	}
}

func TestTheDefaultPortIsTheDaemonsAndPASTOR_DAEMON_PORTOrTheFlagOverrideIt(t *testing.T) {
	s := newSandbox(t)
	daemonURL := func(args ...string) string {
		s.ok(ClaudeCode, append([]string{"--hooks", "command"}, args...)...)
		hooks := s.json("proj/.claude/settings.json")["hooks"].(map[string]any)
		return words(handlers(hooks["PreToolUse"])[0])[4]
	}
	if got := daemonURL(); got != fmt.Sprintf("http://127.0.0.1:%d", client.DefaultPort) {
		t.Fatal(got)
	}
	t.Setenv("PASTOR_DAEMON_PORT", "9555")
	if got := daemonURL(); got != "http://127.0.0.1:9555" {
		t.Fatal(got)
	}
	if got := daemonURL("--daemon-port", "9666"); got != "http://127.0.0.1:9666" {
		t.Fatal(got)
	}
}

func TestTheOwnersHooksSettingsAndServersStay(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/.claude/settings.json", ownerSettings)
	s.put("proj/.mcp.json", ownerServers)
	s.ok(ClaudeCode)
	settings := s.json("proj/.claude/settings.json")
	var owner map[string]any
	json.Unmarshal([]byte(ownerSettings), &owner)
	ownerHooks := owner["hooks"].(map[string]any)
	hooks := settings["hooks"].(map[string]any)
	if !reflect.DeepEqual(settings["permissions"], owner["permissions"]) ||
		!reflect.DeepEqual(hooks["PreToolUse"].([]any)[0], ownerHooks["PreToolUse"].([]any)[0]) || len(hooks["PreToolUse"].([]any)) != 2 ||
		!reflect.DeepEqual(hooks["Stop"].([]any)[0], ownerHooks["Stop"].([]any)[0]) || len(pastorHandlers(hooks["Stop"])) != 1 ||
		!reflect.DeepEqual(hooks["Notification"], ownerHooks["Notification"]) ||
		!reflect.DeepEqual(settings["enabledMcpjsonServers"], []any{"github", "pastor"}) {
		t.Fatalf("settings %v", settings)
	}
	if text := s.text("proj/.claude/settings.json"); strings.Index(text, `"permissions"`) > strings.Index(text, `"hooks"`) {
		t.Fatal("the owner's keys moved")
	}
	servers := s.json("proj/.mcp.json")["mcpServers"].(map[string]any)
	if servers["github"].(map[string]any)["command"] != "gh-mcp" || servers["pastor"] == nil {
		t.Fatalf("servers %v", servers)
	}
}

func TestASecondRunChangesNoByte(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/.claude/settings.json", ownerSettings)
	s.put("proj/CLAUDE.md", "# Payments\n\nRun the tests with make test.\n")
	s.ok(ClaudeCode)
	first := s.files("proj")
	out := s.ok(ClaudeCode)
	if !reflect.DeepEqual(s.files("proj"), first) {
		t.Fatal("the second run changed a file")
	}
	for _, line := range strings.Split(out, "\n")[:5] {
		if !strings.HasPrefix(line, "unchanged ") {
			t.Fatalf("second run said %q", out)
		}
	}
}

func TestANewPortReplacesPastorsHooksWhereTheyStood(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/.claude/settings.json", ownerSettings)
	s.ok(ClaudeCode, "--daemon-port", "9001")
	s.ok(ClaudeCode, "--daemon-port", "9002")
	hooks := s.json("proj/.claude/settings.json")["hooks"].(map[string]any)
	for _, event := range []string{"SessionStart", "UserPromptSubmit", "SessionEnd", "PreToolUse", "PostToolUse", "Stop"} {
		got := pastorHandlers(hooks[event])
		raw, _ := json.Marshal(got)
		if len(got) != 1 || !strings.Contains(string(raw), "127.0.0.1:9002") {
			t.Fatalf("%s: %s", event, raw)
		}
	}
	if handlers(hooks["PreToolUse"])[0]["command"] != "~/bin/audit.sh" {
		t.Fatal("the owner's hook moved")
	}
	args := s.json("proj/.mcp.json")["mcpServers"].(map[string]any)["pastor"].(map[string]any)["args"].([]any)
	if !strings.Contains(args[2].(string), "9002") {
		t.Fatalf("args %v", args)
	}
}

func TestAnExistingPastorSectionIsReplacedInPlaceAndNeverDuplicated(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/CLAUDE.md", "# Payments\n\nIntro.\n\n## Pastor\n\nold rules\n\n## Testing\n\nRun make test.\n")
	s.ok(ClaudeCode)
	s.ok(ClaudeCode)
	text := s.text("proj/CLAUDE.md")
	if strings.Count(text, "## Pastor") != 1 || strings.Contains(text, "old rules") ||
		!strings.HasPrefix(text, "# Payments\n\nIntro.\n\n## Pastor\n") || !strings.HasSuffix(text, "\n\n## Testing\n\nRun make test.\n") {
		t.Fatalf("CLAUDE.md %q", text)
	}
}

func TestCopiesOfTheSectionCollapseIntoOneAndOtherSectionsStay(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/CLAUDE.md", "## Pastor\nA\n\n## Other\nB\n\n## Pastor\nC\n")
	s.ok(ClaudeCode)
	text := s.text("proj/CLAUDE.md")
	if strings.Count(text, "## Pastor") != 1 || !strings.Contains(text, "## Other\nB\n") || strings.Contains(text, "\nC\n") {
		t.Fatalf("CLAUDE.md %q", text)
	}
}

func TestMsgCommandSendsThroughThePastorMCPTool(t *testing.T) {
	s := newSandbox(t)
	s.ok(ClaudeCode)
	text := s.text("proj/.claude/commands/msg.md")
	if text != MsgCommand || !strings.Contains(text, "allowed-tools: mcp__pastor__pastor_send") || !strings.Contains(text, "$ARGUMENTS") {
		t.Fatalf("msg.md %q", text)
	}
}

func TestASettingsFileThatIsNotJSONIsNamedAndNothingIsWritten(t *testing.T) {
	s := newSandbox(t)
	path := s.put("proj/.claude/settings.json", "{not json")
	_, _, err := s.run(ClaudeCode)
	if pe := refused(t, err); !strings.Contains(pe.Message, path) {
		t.Fatalf("message %q", pe.Message)
	}
	if s.text("proj/.claude/settings.json") != "{not json" || !reflect.DeepEqual(keysOf(s.files("proj")), []string{"proj/.claude/settings.json"}) {
		t.Fatalf("files %v", s.files("proj"))
	}
}

func TestAMissingProjectFolderIsRefused(t *testing.T) {
	s := newSandbox(t)
	o := s.options()
	o.Project = filepath.Join(s.root, "nowhere")
	o.Out = &bytes.Buffer{}
	refused(t, ClaudeCode(o))
}

func TestTheStatusLineWrapperKeepsThePersonsOwnLine(t *testing.T) {
	s := newSandbox(t)
	s.put("home/.claude/settings.json", `{"statusLine": {"type": "command", "command": "~/bin/my-line --short"}}`)
	s.ok(ClaudeCode)
	line := s.json("proj/.claude/settings.json")["statusLine"].(map[string]any)["command"].(string)
	got := split(line)
	if got[0] != s.binary || got[2] != "statusline" || got[len(got)-2] != "--command" || got[len(got)-1] != "~/bin/my-line --short" {
		t.Fatalf("status line %q", got)
	}
	s.ok(ClaudeCode, "--daemon-port", "9100")
	again := split(s.json("proj/.claude/settings.json")["statusLine"].(map[string]any)["command"].(string))
	if again[len(again)-1] != "~/bin/my-line --short" || strings.Count(strings.Join(again, " "), "statusline") != 1 {
		t.Fatalf("status line wrapped twice: %q", again)
	}
}

func TestRemoveRestoresEveryFileByteForByte(t *testing.T) {
	s := newSandbox(t)
	exec.Command("git", "init", "-q", s.project).Run()
	s.put("proj/.claude/settings.json", ownerSettings)
	s.put("proj/.mcp.json", ownerServers)
	s.put("proj/CLAUDE.md", "# Payments\n\nRun the tests with make test.\n")
	hook := s.put("proj/.git/hooks/pre-push", "#!/bin/sh\necho mine\n")
	os.Chmod(hook, 0o750)
	before, home := s.files("proj"), s.files("home")
	s.ok(ClaudeCode, "--allow-resume", "--no-answers", "--allow-takeovers", "--pre-push")
	if _, err := os.Stat(filepath.Join(s.project, ".git", "hooks", chained)); err != nil {
		t.Fatal("the person's pre-push hook was not chained")
	}
	s.ok(ClaudeCode, "--allow-resume", "--pre-push")
	out := s.ok(ClaudeCode, "--remove")
	if after := s.files("proj"); !reflect.DeepEqual(after, before) {
		t.Fatalf("not restored:\nbefore %v\nafter  %v\n%s", before, after, out)
	}
	left := s.files("home")
	delete(left, key)
	delete(home, key)
	delete(left, "home/.pastor/")
	delete(home, "home/.pastor/")
	if !reflect.DeepEqual(left, home) {
		t.Fatalf("home not restored: %v\n%s", left, out)
	}
}

func TestRemoveOfAnEmptyProjectLeavesNoFolderBehind(t *testing.T) {
	s := newSandbox(t)
	s.ok(ClaudeCode)
	s.ok(ClaudeCode, "--remove")
	if files := s.files("proj"); !reflect.DeepEqual(files, map[string]string{"proj/": "dir"}) {
		t.Fatalf("left %v", files)
	}
}

func TestRemoveAfterThePersonEditedTakesOnlyPastorOut(t *testing.T) {
	s := newSandbox(t)
	s.put("proj/.claude/settings.json", ownerSettings)
	s.put("proj/CLAUDE.md", "# Payments\n")
	s.ok(ClaudeCode)
	settings := filepath.Join(s.project, ".claude", "settings.json")
	raw, _ := os.ReadFile(settings)
	edited := strings.Replace(string(raw), `"Bash(ls)"`, `"Bash(ls)", "Bash(make test)"`, 1)
	os.WriteFile(settings, []byte(edited), 0o644)
	os.WriteFile(filepath.Join(s.project, "CLAUDE.md"), []byte(s.text("proj/CLAUDE.md")+"\n## Testing\n\nmake test\n"), 0o644)
	out := s.ok(ClaudeCode, "--remove")
	got := s.json("proj/.claude/settings.json")
	var want map[string]any
	json.Unmarshal([]byte(ownerSettings), &want)
	want["permissions"] = map[string]any{"allow": []any{"Bash(ls)", "Bash(make test)"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("settings %v\n%s", got, out)
	}
	if text := s.text("proj/CLAUDE.md"); text != "# Payments\n\n## Testing\n\nmake test\n" {
		t.Fatalf("CLAUDE.md %q", text)
	}
}

func TestNoPrePushPutsBackTheHookItRanFirst(t *testing.T) {
	s := newSandbox(t)
	exec.Command("git", "init", "-q", s.project).Run()
	hook := s.put("proj/.git/hooks/pre-push", "#!/bin/sh\necho mine\n")
	os.Chmod(hook, 0o755)
	before := s.files("proj/.git/hooks")
	s.ok(ClaudeCode, "--pre-push")
	if !strings.Contains(s.text("proj/.git/hooks/pre-push"), s.binary+" pre-push --daemon") {
		t.Fatal("Pastor's pre-push hook was not written")
	}
	s.ok(ClaudeCode, "--no-pre-push")
	if !reflect.DeepEqual(s.files("proj/.git/hooks"), before) {
		t.Fatal("the person's pre-push hook was not put back")
	}
}

func TestAPrePushOutsideARepositoryOrUnderCoreHooksPathIsRefused(t *testing.T) {
	s := newSandbox(t)
	_, _, err := s.run(ClaudeCode, "--pre-push")
	refused(t, err)
	exec.Command("git", "init", "-q", s.project).Run()
	exec.Command("git", "-C", s.project, "config", "core.hooksPath", ".githooks").Run()
	_, _, err = s.run(ClaudeCode, "--pre-push")
	if pe := refused(t, err); !strings.Contains(pe.Hint, "pre-push --daemon") {
		t.Fatalf("hint %q", pe.Hint)
	}
}

func TestCodexWithoutYesOnlyAgentsMDIsWrittenAndTheUserFilesAreShown(t *testing.T) {
	s := newSandbox(t)
	out := s.ok(CodexCLI, "--daemon-port", "9123")
	if files := keysOf(s.files("proj")); !reflect.DeepEqual(files, []string{"proj/AGENTS.md"}) {
		t.Fatalf("project %v", files)
	}
	if _, err := os.Stat(filepath.Join(s.home, ".codex")); err == nil {
		t.Fatal("wrote ~/.codex")
	}
	for _, want := range []string{filepath.Join(s.home, ".codex", "hooks.json"), "[mcp_servers.pastor]",
		`default_tools_approval_mode = "approve"`, s.binary + " hook linger --daemon http://127.0.0.1:9123 --harness codex"} {
		if !strings.Contains(out, want) {
			t.Errorf("the output lacks %q", want)
		}
	}
}

func TestCodexInlineValuesAreTheSameHooksAndServerAsYes(t *testing.T) {
	s := newSandbox(t)
	out, _, err := s.run(CodexCLI, "--daemon-port", "9123", "--inline")
	if err != nil {
		t.Fatal(err)
	}
	ws := split(strings.TrimSpace(out))
	values := map[string]any{}
	for i := 0; i < len(ws); i += 2 {
		if ws[i] != "-c" {
			t.Fatalf("words %q", ws)
		}
		k, v, _ := strings.Cut(ws[i+1], "=")
		values[k] = parseInlineTOML(t, v)
	}
	s.ok(CodexCLI, "--daemon-port", "9123", "--yes")
	hooks := s.json("home/.codex/hooks.json")["hooks"].(map[string]any)
	for event, groups := range hooks {
		if !reflect.DeepEqual(values["hooks."+event], groups) {
			t.Fatalf("%s: inline %v, file %v", event, values["hooks."+event], groups)
		}
	}
	config := s.text("home/.codex/config.toml")
	for k, v := range values {
		if name, ok := strings.CutPrefix(k, "mcp_servers.pastor."); ok {
			if !strings.Contains(config, name+" = "+tomlOf(v)+"\n") {
				t.Fatalf("config lacks %s = %v:\n%s", name, v, config)
			}
		}
	}
}

func TestCodexYesMergesTheHooksAndTheServerAndKeepsTheOwnersEntries(t *testing.T) {
	s := newSandbox(t)
	s.put("home/.codex/hooks.json", ownerCodexHooks)
	s.put("home/.codex/config.toml", ownerConfig)
	s.ok(CodexCLI, "--daemon-port", "9123", "--yes")
	hooks := s.json("home/.codex/hooks.json")["hooks"].(map[string]any)
	if handlers(hooks["PostToolUse"])[0]["command"] != "~/bin/log.sh" {
		t.Fatal("the owner's hook moved")
	}
	post := pastorHandlers(hooks["PostToolUse"])
	if len(post) != 1 || !reflect.DeepEqual(words(post[0]), s.command("post", "http://127.0.0.1:9123", Codex)) {
		t.Fatalf("post %v", post)
	}
	stop := pastorHandlers(hooks["Stop"])
	if len(stop) != 1 || words(stop[0])[2] != "linger" || stop[0]["timeout"] != 35.0 {
		t.Fatalf("stop %v", stop)
	}
	config := s.text("home/.codex/config.toml")
	if !strings.HasPrefix(config, ownerConfig) || !strings.Contains(config, "[mcp_servers.pastor]\ncommand = \"") ||
		!strings.Contains(config, "default_tools_approval_mode = \"approve\"\n") ||
		!strings.Contains(config, `args = ["mcp","--daemon","http://127.0.0.1:9123","--harness","codex","--key-file",`) {
		t.Fatalf("config:\n%s", config)
	}
}

func TestCodexYesTwiceChangesNoByte(t *testing.T) {
	s := newSandbox(t)
	s.put("home/.codex/hooks.json", ownerCodexHooks)
	s.put("home/.codex/config.toml", ownerConfig)
	s.ok(CodexCLI, "--yes")
	first, project := s.files("home/.codex"), s.files("proj")
	out := s.ok(CodexCLI, "--yes")
	if !reflect.DeepEqual(s.files("home/.codex"), first) || !reflect.DeepEqual(s.files("proj"), project) {
		t.Fatal("the second run changed a file")
	}
	for _, line := range strings.Split(out, "\n")[:3] {
		if !strings.HasPrefix(line, "unchanged ") {
			t.Fatalf("second run said %q", out)
		}
	}
}

func TestCodexYesReplacesAnOldPastorTableInPlaceAndKeepsWhatFollows(t *testing.T) {
	s := newSandbox(t)
	s.put("home/.codex/config.toml", "[mcp_servers.pastor]\ncommand = \"python3\"\nargs = [\"old\"]\n\n# my profile\n[profiles.fast]\nmodel = \"gpt-5.6-luna\"\n")
	s.ok(CodexCLI, "--daemon-port", "9124", "--yes")
	config := s.text("home/.codex/config.toml")
	if strings.Count(config, "[mcp_servers.pastor]") != 1 || !strings.HasPrefix(config, "[mcp_servers.pastor]\n") ||
		strings.Contains(config, `"old"`) || !strings.Contains(config, "http://127.0.0.1:9124") ||
		!strings.HasSuffix(config, "\n\n# my profile\n[profiles.fast]\nmodel = \"gpt-5.6-luna\"\n") {
		t.Fatalf("config:\n%s", config)
	}
}

func TestCodexYesWritesIntoCODEX_HOMEWhenItIsSet(t *testing.T) {
	s := newSandbox(t)
	t.Setenv("CODEX_HOME", filepath.Join(s.root, "codex-home"))
	s.ok(CodexCLI, "--yes")
	if files := keysOf(s.files("codex-home")); !reflect.DeepEqual(files, []string{"codex-home/config.toml", "codex-home/hooks.json"}) {
		t.Fatalf("codex home %v", files)
	}
	if _, err := os.Stat(filepath.Join(s.home, ".codex")); err == nil {
		t.Fatal("wrote ~/.codex")
	}
}

func TestCodexInlineAndYesTogetherAreRefusedBeforeAnythingIsWritten(t *testing.T) {
	s := newSandbox(t)
	_, _, err := s.run(CodexCLI, "--inline", "--yes")
	refused(t, err)
	if len(keysOf(s.files("home"))) != 0 || len(keysOf(s.files("proj"))) != 0 {
		t.Fatal("wrote a file")
	}
}

func TestACodexConfigAnotherPastorDefinitionWouldBreakIsLeftAlone(t *testing.T) {
	s := newSandbox(t)
	for _, config := range []string{"[mcp_servers]\npastor = { command = \"x\" }\n", "mcp_servers.pastor.command = \"x\"\n",
		"[mcp_servers.pastor]\ncommand = \"x\"\n\n[mcp_servers.pastor]\ncommand = \"y\"\n"} {
		s.put("home/.codex/config.toml", config)
		_, _, err := s.run(CodexCLI, "--yes")
		refused(t, err)
		if s.text("home/.codex/config.toml") != config {
			t.Fatal("the config changed")
		}
		if files := keysOf(s.files("proj")); len(files) != 0 {
			t.Fatalf("project %v", files)
		}
	}
}

func TestCodexRemoveRestoresTheUserFilesOnceNoProjectNeedsThem(t *testing.T) {
	s := newSandbox(t)
	other := filepath.Join(s.root, "other")
	os.MkdirAll(other, 0o755)
	s.put("home/.codex/hooks.json", ownerCodexHooks)
	s.put("home/.codex/config.toml", ownerConfig)
	before := s.files("home/.codex")
	s.ok(CodexCLI, "--yes")
	o := s.options("--yes")
	o.Project, o.Out = other, &bytes.Buffer{}
	if err := CodexCLI(o); err != nil {
		t.Fatal(err)
	}
	s.ok(CodexCLI, "--remove")
	if reflect.DeepEqual(s.files("home/.codex"), before) {
		t.Fatal("removing one project took Pastor away from the other")
	}
	o.Remove = true
	if err := CodexCLI(o); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(s.files("home/.codex"), before) {
		t.Fatal("the Codex user files were not put back")
	}
	if files := keysOf(s.files("proj")); len(files) != 0 {
		t.Fatalf("project %v", files)
	}
}

// parseInlineTOML reads the inline TOML values pastor install writes: strings, numbers, booleans, arrays and
// inline tables.
func parseInlineTOML(t *testing.T, text string) any {
	t.Helper()
	p := &tomlParser{s: text}
	v := p.value()
	if p.i != len(p.s) || p.err != nil {
		t.Fatalf("not TOML: %q (%v)", text, p.err)
	}
	return v
}

type tomlParser struct {
	s   string
	i   int
	err error
}

func (p *tomlParser) value() any {
	switch c := p.s[p.i]; {
	case c == '"':
		start := p.i
		p.i++
		for p.i < len(p.s) && p.s[p.i] != '"' {
			if p.s[p.i] == '\\' {
				p.i++
			}
			p.i++
		}
		p.i++
		var out string
		p.err = json.Unmarshal([]byte(p.s[start:p.i]), &out)
		return out
	case c == '[':
		p.i++
		out := []any{}
		for p.s[p.i] != ']' {
			out = append(out, p.value())
			if p.s[p.i] == ',' {
				p.i++
			}
		}
		p.i++
		return out
	case c == '{':
		p.i++
		out := map[string]any{}
		for p.s[p.i] != '}' {
			eq := strings.IndexByte(p.s[p.i:], '=')
			k := p.s[p.i : p.i+eq]
			p.i += eq + 1
			out[k] = p.value()
			if p.s[p.i] == ',' {
				p.i++
			}
		}
		p.i++
		return out
	case strings.HasPrefix(p.s[p.i:], "true"):
		p.i += 4
		return true
	case strings.HasPrefix(p.s[p.i:], "false"):
		p.i += 5
		return false
	}
	start := p.i
	for p.i < len(p.s) && strings.IndexByte("0123456789", p.s[p.i]) >= 0 {
		p.i++
	}
	var n float64
	fmt.Sscan(p.s[start:p.i], &n)
	return n
}

func tomlOf(v any) string {
	switch x := v.(type) {
	case []any:
		parts := make([]string, len(x))
		for i, item := range x {
			parts[i] = tomlOf(item)
		}
		return "[" + strings.Join(parts, ",") + "]"
	case string:
		return tomlValue(x)
	}
	return fmt.Sprint(v)
}
