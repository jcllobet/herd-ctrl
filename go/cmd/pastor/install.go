package main

import (
	"bufio"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/install"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

func installCommand(args []string) error {
	targets := map[string]func(install.Options) error{"claude": install.ClaudeCode, "codex": install.CodexCLI}
	if len(args) == 0 || targets[args[0]] == nil {
		return platform.Errorf("invalid_input", "Run pastor install claude in your project's folder (or pastor install codex), "+
			"and pastor install claude --remove to undo it.", "pastor install needs a target: claude or codex")
	}
	target := args[0]
	fs := flag.NewFlagSet("install "+target, flag.ExitOnError)
	var o install.Options
	o.Flags(target, fs)
	fs.Parse(args[1:])
	if o.PrePush && o.NoPrePush {
		return platform.Errorf("invalid_input", "Pass one of them.", "--pre-push and --no-pre-push cannot go together")
	}
	binary, err := os.Executable()
	if err != nil {
		return err
	}
	o.Binary, o.Out, o.Notes = binary, os.Stdout, os.Stderr
	if o.Give == "" && !o.Remove && target == "claude" && terminal() {
		in := bufio.NewReader(os.Stdin)
		o.Ask = func(question string) string {
			fmt.Print(question)
			line, _ := in.ReadString('\n')
			return strings.TrimSpace(line)
		}
	}
	return targets[target](o)
}

func terminal() bool {
	info, err := os.Stdin.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0
}

func doctor() int {
	binary, err := os.Executable()
	if err != nil {
		fmt.Fprintf(os.Stderr, "pastor: %v\n", err)
		return 1
	}
	dir, _ := os.Getwd()
	return install.Doctor(binary, dir, os.Stdout)
}

// codexCommand runs the person's Codex on the app-server shared with the daemon, so the daemon can steer and
// wake its sessions.
func codexCommand(args []string) (int, error) {
	home := client.Home()
	if err := os.MkdirAll(home, 0o700); err != nil {
		return 1, err
	}
	return codex.Launch(codex.Socket(home), filepath.Join(home, "codex-app-server.log"), args, os.Stdin, os.Stdout, os.Stderr)
}
