package client

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

// hookRoute is one hook command: the daemon route it calls, how long it waits, and the harness it assumes.
type hookRoute struct {
	path    string
	limit   time.Duration
	harness string
}

// Hooks are the commands pastor hook runs, one per harness hook. Every quick hook gives up after a second, so a
// hung daemon never holds up a session; the waiting ones wait as long as their harness lets them.
var Hooks = map[string]hookRoute{
	"session":    {"/hook/session", time.Second, "claude-code"},
	"stop":       {"/hook/session", time.Second, "claude-code"},
	"pre":        {"/hook/pre-tool", time.Second, "codex"},
	"post":       {"/hook/post-tool", time.Second, "codex"},
	"linger":     {"/hook/linger", LingerLimit, "codex"},
	"rewake":     {"/hook/wait", WaitLimit, "claude-code"},
	"statusline": {"/hook/statusline", time.Second, "claude-code"},
}

// HookOptions name the daemon, the harness and the key file; empty ones take PASTOR_DAEMON_URL, PASTOR_HARNESS
// and PASTOR_HOME/daemon.key. Command is the person's own status line command, for statusline.
type HookOptions struct {
	Daemon, Harness, KeyFile, Command string
}

// Hook runs one hook: it passes the harness's JSON on stdin to the daemon and prints what the harness expects.
// It exits 0 and prints nothing when the daemon is down or hung. When the daemon refuses the key it prints one
// line naming the key file and exits 1, which the harness shows in the session.
func Hook(kind string, o HookOptions, stdin io.Reader, stdout, stderr io.Writer) int {
	route, ok := Hooks[kind]
	if !ok {
		fmt.Fprintf(stderr, "pastor hook: unknown hook %q\n", kind)
		return 2
	}
	harness := o.Harness
	if harness == "" {
		harness = os.Getenv("PASTOR_HARNESS")
	}
	if harness == "" || kind == "statusline" && o.Harness == "" {
		harness = route.harness
	}
	keyFile := o.KeyFile
	if keyFile == "" {
		keyFile = KeyPath(Home())
	}
	input, _ := io.ReadAll(stdin)
	if len(input) == 0 {
		input = []byte("{}")
	}
	base := DaemonURL(o.Daemon)
	path := route.path + "?harness=" + harness + "&ppid=" + strconv.Itoa(os.Getppid())
	status, answer, err := Call(base, "POST", path, input, ReadKey(keyFile), route.limit)
	code := 0
	switch {
	case err != nil:
	case status >= 400:
		fmt.Fprintf(stderr, "Pastor: the daemon at %s refused this hook; the key in %s is missing or wrong. Run pastor install again.\n",
			base, keyFile)
		code = 1
	default:
		code = answered(kind, answer, stdout, stderr)
	}
	if kind == "statusline" {
		return ownStatusLine(o.Command, input, stdout)
	}
	return code
}

func answered(kind string, answer []byte, stdout, stderr io.Writer) int {
	switch kind {
	case "pre", "post", "linger":
		stdout.Write(answer)
		return 0
	case "rewake":
		if text := strings.TrimSpace(string(answer)); text != "" {
			fmt.Fprintln(stderr, string(answer))
			return 2
		}
	}
	return 0
}

// ownStatusLine runs the person's own status line command with the same input and prints what it prints.
func ownStatusLine(command string, input []byte, stdout io.Writer) int {
	if command == "" {
		return 0
	}
	cmd := exec.Command("sh", "-c", command)
	cmd.Stdin = strings.NewReader(string(input))
	cmd.Stdout = stdout
	cmd.Run()
	return 0
}
