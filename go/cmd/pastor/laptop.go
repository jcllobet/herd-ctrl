package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"syscall"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/daemon"
	"github.com/jcllobet/pastor-ai/go/internal/localmcp"
	"github.com/jcllobet/pastor-ai/go/internal/negotiator"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

func laptop(command string, args []string) (int, error) {
	switch command {
	case "daemon":
		if len(args) > 0 && args[0] == "stop" {
			fs := flag.NewFlagSet("daemon stop", flag.ExitOnError)
			url := fs.String("daemon", "", "daemon URL")
			fs.Parse(args[1:])
			return client.Stop(*url, os.Stdout, os.Stderr)
		}
		return 0, runDaemon(args)
	case "send":
		return send(args)
	case "status":
		fs := flag.NewFlagSet("status", flag.ExitOnError)
		url := fs.String("daemon", "", "daemon URL")
		fs.Parse(args)
		return client.Status(*url, os.Stdout)
	case "takeover":
		return takeover(args)
	case "suggestions":
		return suggestions(args)
	case "hook":
		return hook(args)
	}
	return prePush(args)
}

type many []string

func (m *many) String() string     { return fmt.Sprint(*m) }
func (m *many) Set(v string) error { *m = append(*m, v); return nil }

func send(args []string) (int, error) {
	fs := flag.NewFlagSet("send", flag.ExitOnError)
	var to many
	fs.Var(&to, "to", "an owner (jan), an agent (jan/claude-code#ab12cd34), or a thread (t_...); repeat for more")
	text := fs.String("text", "", "the message")
	act := fs.String("act", "", "say, ask, answer, ... (default say, or answer with --in-reply-to)")
	urgency := fs.String("urgency", "", "interrupt (default), normal or low")
	reply := fs.String("in-reply-to", "", "the message id this answers")
	thread := fs.String("thread", "", "the thread to post in")
	url := fs.String("daemon", "", "daemon URL")
	fs.Parse(args)
	if len(to) == 0 || *text == "" {
		return 0, platform.Errorf("invalid_input", "Run pastor send --to jan --text \"...\".", "pastor send needs --to and --text")
	}
	arguments := map[string]any{"text": *text, "to": []string(to)}
	if len(to) == 1 {
		arguments["to"] = to[0]
	}
	for name, v := range map[string]string{"act": *act, "urgency": *urgency, "in_reply_to": *reply, "thread": *thread} {
		if v != "" {
			arguments[name] = v
		}
	}
	return client.Send(*url, arguments, os.Stdout)
}

func takeover(args []string) (int, error) {
	fs := flag.NewFlagSet("takeover", flag.ExitOnError)
	url := fs.String("daemon", "", "daemon URL")
	fs.Parse(args)
	if fs.NArg() != 2 || fs.Arg(0) != "stop" {
		return 0, platform.Errorf("invalid_input", "Run pastor takeover stop TASK, with the task id such as t_01JDA0.",
			"pastor takeover takes: stop TASK")
	}
	return client.TakeoverStop(*url, fs.Arg(1), os.Stdout)
}

func suggestions(args []string) (int, error) {
	fs := flag.NewFlagSet("suggestions", flag.ExitOnError)
	url := fs.String("daemon", "", "daemon URL")
	repo := fs.String("repo", "", "list the suggestions on this repository (default: the ones you made)")
	note := fs.String("note", "", "a note with an accept")
	reason := fs.String("reason", "", "why, with a decline")
	action := "list"
	if len(args) > 0 && (args[0] == "accept" || args[0] == "decline" || args[0] == "list") {
		action, args = args[0], args[1:]
	}
	id := ""
	if action != "list" && len(args) > 0 && args[0] != "" && args[0][0] != '-' {
		id, args = args[0], args[1:]
	}
	fs.Parse(args)
	switch {
	case action != "list" && id == "":
		return 0, platform.Errorf("invalid_input", "Run pastor suggestions accept ID, or pastor suggestions decline ID --reason \"...\".",
			"pastor suggestions %s needs the suggestion's id", action)
	case action == "decline" && *reason == "":
		return 0, platform.Errorf("invalid_input", "Say why, so its author knows: --reason \"...\".", "a decline needs --reason")
	}
	return client.Suggestions(*url, map[string]any{"action": action, "id": id, "repo": *repo, "note": *note, "reason": *reason}, os.Stdout)
}

func hook(args []string) (int, error) {
	if len(args) == 0 {
		return 0, platform.Errorf("invalid_input", "Run pastor hook session, stop, pre, post, linger, rewake or statusline.",
			"pastor hook needs the hook's name")
	}
	fs := flag.NewFlagSet("hook "+args[0], flag.ExitOnError)
	var o client.HookOptions
	fs.StringVar(&o.Daemon, "daemon", "", "daemon URL (PASTOR_DAEMON_URL)")
	fs.StringVar(&o.Harness, "harness", "", "claude-code or codex (PASTOR_HARNESS)")
	fs.StringVar(&o.KeyFile, "key-file", "", "the daemon key (PASTOR_HOME/daemon.key)")
	fs.StringVar(&o.Command, "command", "", "statusline: the person's own status line command, run with the same input")
	fs.Parse(args[1:])
	return client.Hook(args[0], o, os.Stdin, os.Stdout, os.Stderr), nil
}

func prePush(args []string) (int, error) {
	fs := flag.NewFlagSet("pre-push", flag.ExitOnError)
	url := fs.String("daemon", "", "daemon URL")
	keyFile := fs.String("key-file", "", "the daemon key (PASTOR_HOME/daemon.key)")
	fs.Parse(args)
	remote := "origin"
	if fs.NArg() > 0 {
		remote = fs.Arg(0)
	}
	return client.PrePush(*url, *keyFile, remote, os.Stdin, os.Stderr), nil
}

func mcp(args []string) error {
	fs := flag.NewFlagSet("mcp", flag.ExitOnError)
	var o localmcp.Options
	fs.StringVar(&o.Daemon, "daemon", "", "daemon URL (PASTOR_DAEMON_URL)")
	fs.StringVar(&o.Harness, "harness", "", "claude-code or codex (PASTOR_HARNESS)")
	fs.StringVar(&o.KeyFile, "key-file", "", "the daemon key (PASTOR_HOME/daemon.key)")
	fs.Parse(args)
	if _, ok := adapters.Harnesses[o.Harness]; o.Harness != "" && !ok {
		return platform.Errorf("invalid_input", "Pass --harness claude-code or --harness codex.", "unknown harness %q", o.Harness)
	}
	return localmcp.New(o).Serve(os.Stdin, os.Stdout)
}

func ownerToken(owner, tokenFile string) (string, error) {
	if tokenFile != "" {
		var tokens map[string]struct{ Owner string }
		raw, err := os.ReadFile(tokenFile)
		if err == nil {
			err = json.Unmarshal(raw, &tokens)
		}
		if err != nil || tokens[owner].Owner == "" {
			return "", platform.Errorf("invalid_input", "Pass the file pastor serve --bootstrap-owner-tokens wrote, or set PASTOR_TOKEN.",
				"%s has no owner token for %s", tokenFile, owner)
		}
		return tokens[owner].Owner, nil
	}
	if t := os.Getenv("PASTOR_TOKEN"); t != "" {
		return t, nil
	}
	return "", platform.Errorf("invalid_input", "Pass --token-file FILE, or set PASTOR_TOKEN.", "no owner token")
}

func runDaemon(args []string) error {
	port := client.Port(0, 0)
	fs := flag.NewFlagSet("daemon", flag.ExitOnError)
	hubURL := fs.String("hub", os.Getenv("PASTOR_HUB_URL"), "hub URL (PASTOR_HUB_URL)")
	owner := fs.String("owner", os.Getenv("PASTOR_OWNER"), "whose daemon this is (PASTOR_OWNER)")
	tokenFile := fs.String("token-file", "", "owner tokens file from pastor serve; else PASTOR_TOKEN")
	fs.IntVar(&port, "port", port, "port on 127.0.0.1, 0 for a free one (PASTOR_DAEMON_PORT)")
	linger := fs.Float64("linger-s", client.LingerS, "how long a Codex turn end waits for a message")
	space := fs.String("space", os.Getenv("PASTOR_SPACE"), "space for every session, instead of each project's git remote")
	fs.Parse(args)
	if *hubURL == "" || *owner == "" {
		return platform.Errorf("invalid_input", "Run pastor daemon --hub https://... --owner jesus, or set PASTOR_HUB_URL and PASTOR_OWNER.",
			"the daemon needs --hub and --owner")
	}
	token, err := ownerToken(*owner, *tokenFile)
	if err != nil {
		return err
	}
	home := client.Home()
	d, err := daemon.New(*owner, token, *hubURL, home, daemon.Options{LingerS: *linger, Space: *space})
	if err != nil {
		return err
	}
	srv, err := daemon.Listen(d, port)
	if err != nil {
		return err
	}
	if err := client.WriteRecord(home, srv.URL, *owner); err != nil {
		return err
	}
	defer client.RemoveRecord(home)
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT)
	go func() {
		<-stop
		d.Close()
		srv.Close()
	}()
	d.SetNegotiator(negotiator.Negotiator{Home: home}.Next)
	d.Start()
	go daemon.Watchdog(d, os.Exit)
	fmt.Printf("ready %s owner=%s hub=%s\n", srv.URL, *owner, *hubURL)
	err = srv.Serve()
	d.Close()
	return err
}
