package adapters

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	transcriptTail = 256 * 1024
	resumeLimit    = 2 * time.Hour
	forkTools      = "Read,Grep,Glob"
	forkTurns      = 8
	takeoverTools  = "Bash,Read,Edit,Write,Glob,Grep,mcp__pastor"
	takeoverTurns  = 60
)

var (
	limits      = map[string]bool{"rate_limit": true, "billing_error": true}
	passing     = map[string]bool{"overloaded": true, "server_error": true}
	usageErrors = map[string]bool{"usage_limit_reached": true, "model_requires_usage_credits": true}
	unsafe      = regexp.MustCompile(`[^A-Za-z0-9/._-]+`)
	forkVars    = []string{"HOME", "USER", "LOGNAME", "PATH", "SHELL", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
		"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS"}
)

func rejected(info map[string]any) (*int64, bool) {
	if info["status"] != "rejected" {
		return nil, false
	}
	return resetAt(info["resetsAt"], 1000), true
}

func lastError(transcript string) map[string]any {
	raw := ReadRegular(transcript, transcriptTail, 0, true)
	lines := strings.Split(string(raw), "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		var entry map[string]any
		if json.Unmarshal([]byte(lines[i]), &entry) == nil && entry["isApiErrorMessage"] == true {
			return entry
		}
	}
	return map[string]any{}
}

func used(windows map[string]any, fraction, reset string, scale float64, source string) *Signal {
	var best *Signal
	bestUsed := math.Inf(-1)
	for _, name := range sortedKeys(windows) {
		w, ok := windows[name].(map[string]any)
		if !ok {
			continue
		}
		f, ok := number(w[fraction])
		if !ok {
			continue
		}
		f /= scale
		if f > bestUsed {
			u := min(1.0, max(0.0, f))
			bestUsed = f
			best = &Signal{Kind: Usage, Reason: "usage_low", ResetsAtMS: resetAt(w[reset], 1000), Source: source,
				Utilization: &u, Window: name}
		}
	}
	return best
}

func number(v any) (float64, bool) {
	switch n := v.(type) {
	case float64:
		return n, true
	case json.Number:
		f, err := n.Float64()
		return f, err == nil
	}
	return 0, false
}

func mapOf(v any) map[string]any {
	m, _ := v.(map[string]any)
	if m == nil {
		return map[string]any{}
	}
	return m
}

// Presence reads a Claude Code payload: a stream-json rate_limit_event, a status line's rate_limits, or a hook.
func Presence(harness string, payload map[string]any) *Signal {
	if harness != "claude-code" {
		return nil
	}
	if payload["type"] == "rate_limit_event" {
		info := mapOf(payload["rate_limit_info"])
		if resets, ok := rejected(info); ok {
			return &Signal{Kind: Limited, Reason: "usage_limit", ResetsAtMS: resets, Source: "rate_limit_event"}
		}
		windows := map[string]any{}
		for k, v := range mapOf(info["unifiedWindows"]) {
			windows[k] = v
		}
		if kind, _ := info["rateLimitType"].(string); kind != "" {
			if _, ok := windows[kind]; !ok {
				windows[kind] = map[string]any{"utilization": info["utilization"], "resetsAt": info["resetsAt"]}
			}
		}
		return used(windows, "utilization", "resetsAt", 1.0, "rate_limit_event")
	}
	if limits, ok := payload["rate_limits"].(map[string]any); ok {
		return used(limits, "used_percentage", "resets_at", 100.0, "status_line")
	}
	event, _ := payload["hook_event_name"].(string)
	if kind, ok := Events[event]; ok {
		return &Signal{Kind: kind}
	}
	if event != "StopFailure" {
		return nil
	}
	return stopFailure(payload)
}

func stopFailure(payload map[string]any) *Signal {
	failure, _ := payload["error"].(string)
	if passing[failure] {
		return &Signal{Kind: Trouble, Detail: failure}
	}
	if !limits[failure] {
		return nil
	}
	transcript, _ := payload["transcript_path"].(string)
	entry := lastError(transcript)
	resets, wasRejected := rejected(mapOf(mapOf(entry["apiErrorParams"])["rate_limit_info"]))
	apiError, _ := entry["apiError"].(string)
	usage := failure == "billing_error" || usageErrors[apiError] || wasRejected
	if resets != nil && *resets == 0 {
		resets = nil
	}
	platform.Log("pause.signal", "error", failure, "usage", usage, "resets_at_ms", resets)
	reason := "rate_limit"
	if usage {
		reason = "usage_limit"
	}
	return &Signal{Kind: Limited, Reason: reason, ResetsAtMS: resets, Source: "stop_failure", Detail: failure}
}

// Binary is the claude command, falling back to where its own installer would put it.
func Binary() string {
	if found := CLI("claude"); found != "" {
		return found
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".local", "bin", "claude")
}

func resumeArgv(sessionID string) []string {
	return []string{Binary(), "-p", "--resume", sessionID, "--output-format", "stream-json", "--verbose",
		"--allowedTools", "mcp__pastor"}
}

func takeoverArgv(sessionID, settings, mcp string, again bool) []string {
	argv := []string{Binary(), "-p"}
	if again {
		argv = append(argv, "--resume", sessionID)
	} else {
		argv = append(argv, "--session-id", sessionID)
	}
	argv = append(argv, "--settings", settings, "--mcp-config", mcp, "--permission-mode", "acceptEdits",
		"--allowedTools", takeoverTools, "--max-turns", fmt.Sprint(takeoverTurns), "--output-format", "stream-json", "--verbose")
	if model := os.Getenv("PASTOR_TAKEOVER_MODEL"); model != "" {
		argv = append(argv, "--model", model)
	}
	if sources := os.Getenv("PASTOR_TAKEOVER_SETTING_SOURCES"); sources != "" {
		argv = append(argv, "--setting-sources", sources)
	}
	return argv
}

func Resume(id Identity, text string) (*Turn, error) {
	return start(resumeArgv(id.SessionID), id.Cwd, text)
}

// Takeover starts, or with again resumes, a takeover session in its clone.
func Takeover(id Identity, text, settings, mcp string, again bool) (*Turn, error) {
	return start(takeoverArgv(id.SessionID, settings, mcp, again), id.Cwd, text)
}

func start(argv []string, cwd, text string) (*Turn, error) {
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir = cwd
	cmd.Stdin = strings.NewReader(text)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	deadline := time.Now().Add(resumeLimit)
	return &Turn{PID: cmd.Process.Pid, Events: func(yield func(map[string]any) bool) {
		defer end(cmd)
		lines := make(chan string)
		go func() {
			defer close(lines)
			sc := bufio.NewScanner(out)
			sc.Buffer(make([]byte, 1<<16), 1<<24)
			for sc.Scan() {
				lines <- sc.Text()
			}
		}()
		timer := time.NewTimer(time.Until(deadline))
		defer timer.Stop()
		for {
			select {
			case line, ok := <-lines:
				if !ok {
					return
				}
				var event map[string]any
				if json.Unmarshal([]byte(line), &event) == nil && event != nil && !yield(event) {
					go drain(lines)
					return
				}
			case <-timer.C:
				go drain(lines)
				return
			}
		}
	}}, nil
}

func drain(lines chan string) {
	for range lines {
	}
}

// end kills the turn's whole process group, so a child still holding its output cannot keep it alive.
func end(cmd *exec.Cmd) {
	syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	cmd.Wait()
}

func configDir() string {
	dir := os.Getenv("CLAUDE_CONFIG_DIR")
	if dir == "" {
		home, _ := os.UserHomeDir()
		dir = filepath.Join(home, ".claude")
	}
	if real, err := filepath.EvalSymlinks(dir); err == nil {
		return real
	}
	return dir
}

func forkSettings(b Boundary) string {
	var deny []string
	for _, name := range b.Names {
		deny = append(deny, "Read(**/"+name+")")
	}
	for _, path := range append(append([]string{}, b.Paths...), configDir()) {
		pattern := unsafe.ReplaceAllString(path, "*")
		deny = append(deny, "Read(/"+pattern+")", "Read(/"+pattern+"/**)")
	}
	raw, _ := json.Marshal(map[string]any{"disableAllHooks": true, "permissions": map[string]any{"deny": deny}})
	return string(raw)
}

func forkArgv(sessionID string, b Boundary) []string {
	argv := []string{Binary(), "-p", "--resume", sessionID, "--fork-session", "--no-session-persistence",
		"--tools", forkTools, "--permission-mode", "dontAsk", "--strict-mcp-config", "--setting-sources", "",
		"--settings", forkSettings(b), "--max-turns", fmt.Sprint(forkTurns), "--output-format", "json"}
	if model := os.Getenv("PASTOR_FORK_MODEL"); model != "" {
		argv = append(argv, "--model", model)
	}
	return argv
}

func forkEnv() []string {
	keep := map[string]bool{}
	for _, name := range forkVars {
		keep[name] = true
	}
	var env []string
	for _, kv := range os.Environ() {
		name, _, _ := strings.Cut(kv, "=")
		if keep[name] || strings.HasPrefix(name, "ANTHROPIC_") {
			env = append(env, kv)
		}
	}
	return env
}

// ForkAsk answers prompt from a read-only fork of the session, within timeout.
func ForkAsk(id Identity, prompt string, timeout time.Duration, b Boundary) (string, error) {
	limit := time.Duration(math.Ceil(timeout.Seconds())) * time.Second
	argv := forkArgv(id.SessionID, b)
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir, cmd.Env = b.Root, forkEnv()
	cmd.Stdin = strings.NewReader(prompt)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return "", err
	}
	if err := cmd.Start(); err != nil {
		return "", &ForkFailed{fmt.Sprintf("the fork could not start (%v)", err)}
	}
	read := make(chan []byte, 1)
	go func() { raw, _ := io.ReadAll(out); read <- raw }()
	var raw []byte
	select {
	case raw = <-read:
	case <-ctx.Done():
	}
	syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	cmd.Wait()
	if raw == nil {
		return "", &ForkFailed{fmt.Sprintf("the fork ran past its %d s limit", int(limit.Seconds()))}
	}
	return answer(raw, cmd.ProcessState.ExitCode())
}

func answer(raw []byte, code int) (string, error) {
	if !utf8.Valid(raw) {
		return "", &ForkFailed{"the fork printed bytes that are not text"}
	}
	var result map[string]any
	if json.Unmarshal(raw, &result) != nil || result == nil {
		return "", &ForkFailed{fmt.Sprintf("the fork exited %d without an answer", code)}
	}
	text, _ := result["result"].(string)
	text = strings.TrimSpace(text)
	if code != 0 || result["is_error"] == true || text == "" {
		why := text
		if len(why) > 200 {
			why = why[:200]
		}
		if why == "" {
			why = fmt.Sprint(result["subtype"])
		}
		return "", &ForkFailed{"the fork ended without an answer: " + why}
	}
	return text, nil
}
