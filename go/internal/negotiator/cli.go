package negotiator

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	callsPerHour = 60
	hourMS       = 3_600_000
	timeoutS     = 60.0
	codexModel   = "gpt-5.6-luna"
)

var (
	claudeOptional = []string{"--safe-mode", "--no-session-persistence", "--json-schema"}
	runnerOrder    = []string{"claude", "codex"}
	budgetMu       sync.Mutex
	supportsMu     sync.Mutex
	supports       = map[string][]string{}
)

type runner struct {
	argv   func(cwd string, schema M) ([]string, error)
	answer func(stdout []byte, cwd string) (string, bool)
}

var runners = map[string]runner{"claude": {claudeArgv, claudeAnswer}, "codex": {codexArgv, codexAnswer}}

func claudeSupports(executable string) []string {
	supportsMu.Lock()
	defer supportsMu.Unlock()
	if known, ok := supports[executable]; ok {
		return known
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	out, _ := exec.CommandContext(ctx, executable, "--help").Output()
	var known []string
	for _, flag := range claudeOptional {
		if bytes.Contains(out, []byte(flag)) {
			known = append(known, flag)
		}
	}
	supports[executable] = known
	return known
}

func claudeArgv(_ string, schema M) ([]string, error) {
	executable := adapters.CLI("claude")
	if executable == "" {
		executable = "claude"
	}
	argv := []string{executable, "-p", "--model", "haiku", "--output-format", "json", "--tools", "",
		"--setting-sources", "project", "--strict-mcp-config", "--mcp-config", `{"mcpServers": {}}`}
	shaped := false
	for _, flag := range claudeSupports(executable) {
		if flag == "--json-schema" {
			shaped = true
		} else {
			argv = append(argv, flag)
		}
	}
	if shaped {
		argv = append(argv, "--json-schema", encode(schema))
	}
	return argv, nil
}

func claudeAnswer(stdout []byte, _ string) (string, bool) {
	var result struct {
		IsError bool `json:"is_error"`
		Result  *string
	}
	if json.Unmarshal(stdout, &result) != nil || result.IsError || result.Result == nil {
		return "", false
	}
	return *result.Result, true
}

func codexArgv(cwd string, schema M) ([]string, error) {
	if err := os.WriteFile(filepath.Join(cwd, "schema.json"), []byte(encode(schema)), 0o600); err != nil {
		return nil, err
	}
	executable := adapters.CLI("codex")
	if executable == "" {
		executable = "codex"
	}
	return []string{executable, "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--disable", "hooks",
		"-s", "read-only", "-m", codexModel, "-c", "model_reasoning_effort=low", "-C", cwd,
		"--output-schema", filepath.Join(cwd, "schema.json"), "-o", filepath.Join(cwd, "answer.txt"), "-"}, nil
}

func codexAnswer(_ []byte, cwd string) (string, bool) {
	raw, err := os.ReadFile(filepath.Join(cwd, "answer.txt"))
	return string(raw), err == nil
}

// choice is PASTOR_NEGOTIATOR (claude, codex or off), else the first CLI this laptop has.
func choice() string {
	if named := strings.ToLower(strings.TrimSpace(os.Getenv("PASTOR_NEGOTIATOR"))); named != "" {
		return named
	}
	for _, name := range runnerOrder {
		if adapters.CLI(name) != "" {
			return name
		}
	}
	return "off"
}

// spend counts one model call against the owner's hour, in a file so a restarted daemon keeps counting.
func spend(home, owner string) bool {
	budgetMu.Lock()
	defer budgetMu.Unlock()
	path := filepath.Join(home, "negotiator", "calls-"+owner+".json")
	var calls []int64
	if raw, err := os.ReadFile(path); err == nil {
		json.Unmarshal(raw, &calls)
	}
	now := platform.NowMS()
	var recent []int64
	for _, at := range calls {
		if now-at < hourMS {
			recent = append(recent, at)
		}
	}
	if len(recent) >= callsPerHour {
		return false
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		platform.Log("negotiator.budget_unwritable", "file", path, "error", err.Error())
		return false
	}
	raw, _ := json.Marshal(append(recent, now))
	if err := platform.WriteFile(path, raw, 0o600); err != nil {
		platform.Log("negotiator.budget_unwritable", "file", path, "error", err.Error())
		return false
	}
	return true
}

func timeout() time.Duration {
	s, err := strconv.ParseFloat(os.Getenv("PASTOR_NEGOTIATOR_TIMEOUT_S"), 64)
	if err != nil || s <= 0 {
		s = timeoutS
	}
	return time.Duration(s * float64(time.Second))
}

func environ() []string {
	var out []string
	for _, kv := range os.Environ() {
		if !strings.HasPrefix(kv, "PASTOR_") {
			out = append(out, kv)
		}
	}
	return out
}

// Ask runs one model call with prompt in an empty folder, with no Pastor variables, tools or hooks, and returns
// its answer; false when there is no negotiator, the owner's hour is spent, or the CLI failed or ran too long.
func Ask(prompt string, schema M, owner, home string) (string, bool) {
	name := choice()
	r, ok := runners[name]
	if !ok {
		return "", false
	}
	if !spend(home, owner) {
		platform.Log("negotiator.budget_spent", "owner", owner, "per_hour", callsPerHour)
		return "", false
	}
	cwd, err := os.MkdirTemp("", "pastor-negotiator-")
	if err != nil {
		return "", false
	}
	defer os.RemoveAll(cwd)
	argv, err := r.argv(cwd, schema)
	if err != nil {
		return "", false
	}
	stdout, err := run(argv, cwd, prompt, timeout())
	if err != nil {
		platform.Log("negotiator.cli_failed", "cli", name, "error", err.Error())
		return "", false
	}
	return r.answer(stdout, cwd)
}

func run(argv []string, cwd, stdin string, limit time.Duration) ([]byte, error) {
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir, cmd.Env = cwd, environ()
	cmd.Stdin = strings.NewReader(stdin)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = time.Second
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	timer := time.AfterFunc(limit, func() { syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) })
	err := cmd.Wait()
	if !timer.Stop() {
		return nil, errors.New("timed out")
	}
	syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	return out.Bytes(), err
}
