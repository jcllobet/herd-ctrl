package main

import (
	"bufio"
	"bytes"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/laptoptest"
)

// Ports of test_cli.py, and the README's getting started run command by command: a hub, a teammate invited and
// let in, their daemon, pastor install and pastor doctor.

type cli struct {
	t   *testing.T
	env []string
}

func (c *cli) run(dir string, args ...string) (int, string, string) {
	c.t.Helper()
	cmd := exec.Command(pastorBinary(c.t), args...)
	cmd.Dir, cmd.Env = dir, c.env
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	err := cmd.Run()
	code := 0
	if exit, ok := err.(*exec.ExitError); ok {
		code = exit.ExitCode()
	} else if err != nil {
		c.t.Fatal(err)
	}
	return code, out.String(), errOut.String()
}

func newCLI(t *testing.T, home string) *cli {
	return &cli{t: t, env: []string{"PATH=" + filepath.Dir(pastorBinary(t)) + string(os.PathListSeparator) + os.Getenv("PATH"),
		"HOME=" + home, "PASTOR_HOME=" + filepath.Join(home, ".pastor"), "PASTOR_LOG=off"}}
}

func TestNoCommandPrintsTheGettingStartedGuide(t *testing.T) {
	c := newCLI(t, t.TempDir())
	code, out, _ := c.run("")
	if code != 0 || !strings.Contains(out, "Getting started") || !strings.Contains(out, "pastor install claude") ||
		!strings.Contains(out, "pastor doctor") {
		t.Fatalf("%d %q", code, out)
	}
	if code, out, _ := c.run("", "help"); code != 0 || !strings.Contains(out, "pastor install codex") {
		t.Fatalf("help %d %q", code, out)
	}
}

func TestAnUnknownCommandSaysWhatToRun(t *testing.T) {
	c := newCLI(t, t.TempDir())
	code, _, errOut := c.run("", "nonsense")
	if code != 2 || !strings.Contains(errOut, `unknown command "nonsense"`) || !strings.Contains(errOut, "pastor help") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestInstallNeedsAKnownTarget(t *testing.T) {
	c := newCLI(t, t.TempDir())
	for _, args := range [][]string{{"install"}, {"install", "vim"}} {
		code, _, errOut := c.run("", args...)
		if code != 1 || !strings.Contains(errOut, "needs a target: claude or codex") || !strings.Contains(errOut, "pastor install claude") {
			t.Fatalf("%v: %d %q", args, code, errOut)
		}
	}
}

func TestSendAndStatusWithNoDaemonSayHowToStartIt(t *testing.T) {
	c := newCLI(t, t.TempDir())
	c.env = append(c.env, "PASTOR_DAEMON_URL=http://127.0.0.1:1")
	for _, args := range [][]string{{"send", "--to", "jan", "--text", "hi"}, {"status"}} {
		code, out, errOut := c.run("", args...)
		if code == 0 || !strings.Contains(out+errOut, "pastor daemon --hub") {
			t.Fatalf("%v: %d %q %q", args, code, out, errOut)
		}
	}
}

// background starts a long-running pastor command and returns its first line of output.
func (c *cli) background(dir string, args ...string) string {
	c.t.Helper()
	cmd := exec.Command(pastorBinary(c.t), args...)
	cmd.Dir, cmd.Env = dir, c.env
	stdout, _ := cmd.StdoutPipe()
	cmd.Stderr = io.Discard
	if err := cmd.Start(); err != nil {
		c.t.Fatal(err)
	}
	c.t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
	lines := make(chan string, 1)
	go func() {
		line, _ := bufio.NewReader(stdout).ReadString('\n')
		lines <- strings.TrimSpace(line)
		io.Copy(io.Discard, stdout)
	}()
	select {
	case line := <-lines:
		return line
	case <-time.After(20 * time.Second):
		c.t.Fatalf("pastor %v printed nothing", args)
	}
	return ""
}

func TestTheGettingStartedStepsWorkAsWritten(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	operator := newCLI(t, filepath.Join(root, "jesus"))
	operator.env = append(operator.env, "PASTOR_OWNERS=jesus")
	hub := operator.background(root, "serve", "--db", filepath.Join(root, "hub.db"), "--port", "0", "--bootstrap-owner-tokens", "tokens.json")
	if !strings.HasPrefix(hub, "http://127.0.0.1:") {
		t.Fatalf("serve printed %q", hub)
	}
	ok := func(c *cli, dir string, args ...string) string {
		t.Helper()
		code, out, errOut := c.run(dir, args...)
		if code != 0 {
			t.Fatalf("pastor %v: %d\n%s%s", args, code, out, errOut)
		}
		return out
	}
	if out := ok(operator, root, "invite", "jan", "--hub", hub, "--token-file", "tokens.json", "--as", "jesus"); !strings.Contains(out, "pastor join jan") {
		t.Fatalf("invite said %q", out)
	}
	ok(operator, root, "join", "jan", "--hub", hub, "--token-file", "tokens.json", "--as", "jesus", "--out", "jan.json")
	if info, err := os.Stat(filepath.Join(root, "jan.json")); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("jan.json: %v", err)
	}

	jan := newCLI(t, filepath.Join(root, "jan"))
	project := filepath.Join(root, "payments")
	laptoptest.Git(t, root, "init", "-q", "--bare", "-b", "main", filepath.Join(root, "payments.git"))
	laptoptest.Git(t, root, "clone", "-q", filepath.Join(root, "payments.git"), project)
	laptoptest.Git(t, project, "-c", "user.name=jan", "-c", "user.email=jan@example.com", "commit", "-q", "--allow-empty", "-m", "start")
	laptoptest.Git(t, project, "push", "-q", "origin", "main")
	ready := jan.background(root, "daemon", "--hub", hub, "--owner", "jan", "--token-file", filepath.Join(root, "jan.json"), "--port", "0")
	if !strings.HasPrefix(ready, "ready http://127.0.0.1:") {
		t.Fatalf("daemon printed %q", ready)
	}
	port := strings.Fields(ready)[1][len("http://127.0.0.1:"):]

	code, out, _ := jan.run(project, "doctor")
	if code != 1 || !strings.Contains(out, "FAIL  repository access: jan has no access to local/payments") ||
		!strings.Contains(out, "pastor access jan --repo local/payments") || !strings.Contains(out, "FAIL  hooks installed") {
		t.Fatalf("doctor before access and install: %d\n%s", code, out)
	}
	ok(operator, root, "access", "jan", "--repo", "local/payments", "--hub", hub, "--token-file", "tokens.json", "--as", "jesus")
	if out := ok(operator, root, "sharing", "on", "--hub", hub, "--token-file", "tokens.json", "--as", "jesus"); !strings.Contains(out, "Token sharing is on") {
		t.Fatalf("sharing on printed %q", out)
	}
	if code, _, _ := operator.run(root, "sharing", "maybe", "--hub", hub, "--token-file", "tokens.json", "--as", "jesus"); code == 0 {
		t.Fatal("sharing maybe was accepted")
	}
	ok(jan, project, "install", "claude", "--daemon-port", port, "--give", "window")
	code, out, _ = jan.run(project, "doctor")
	if code != 0 || strings.Contains(out, "FAIL") || strings.Contains(out, "skip") {
		t.Fatalf("doctor after setup: %d\n%s", code, out)
	}
	for _, check := range []string{"pastor on PATH", "daemon running", "hub reachable", "owner token", "membership",
		"git remote", "repository access", "hooks installed", "MCP server installed"} {
		if !strings.Contains(out, "ok    "+check) {
			t.Errorf("doctor did not pass %s:\n%s", check, out)
		}
	}

	os.WriteFile(filepath.Join(root, "jan", ".pastor", "daemon.key"), []byte("X-Pastor-Key: 00\n"), 0o600)
	code, out, _ = jan.run(project, "doctor")
	if code != 1 || !strings.Contains(out, "FAIL  daemon running: the daemon at") || !strings.Contains(out, "refused the key") {
		t.Fatalf("doctor with a wrong key: %d\n%s", code, out)
	}
}
