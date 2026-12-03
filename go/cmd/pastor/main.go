// Command pastor is the hub, the daemon, the hook client, the MCP server and the CLI in one binary.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/bridge/board"
	"github.com/jcllobet/pastor-ai/go/internal/client"
	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/hub"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

var version = "dev"

const guide = `Pastor lets your coding agent work with your teammates' agents: messages, questions, safe edits on
one main branch, and handing unfinished work over. One hub serves the team; each laptop runs a daemon.

Getting started
  1. One person runs the hub and gets the first tokens:
       PASTOR_OWNERS=jesus pastor serve --bootstrap-owner-tokens tokens.json
  2. That member lets a teammate in, and hands them the file it writes:
       pastor invite jan --hub HUB_URL --token-file tokens.json --as jesus
       pastor join jan --hub HUB_URL --token-file tokens.json --as jesus --out jan.json
       pastor access jan --repo github.com/acme/payments --hub HUB_URL --token-file tokens.json --as jesus
  3. Each person starts their daemon and leaves it running:
       pastor daemon --hub HUB_URL --owner jan --token-file jan.json
  4. In each project's folder, connect the harness:
       pastor install claude          (or: pastor install codex --yes)
  5. Check the whole setup, with a fix for anything wrong:
       pastor doctor

Every command: pastor help
`

const usage = `pastor: a trusted protocol for agents that work together.

The hub, and letting people in:
  pastor serve [--db FILE] [--bind ADDR] [--port N] [--bootstrap-owner-tokens FILE] [--board URL]
  pastor invite LOGIN --hub URL --token-file FILE --as NAME
  pastor join LOGIN --hub URL --token-file FILE --as NAME [--out FILE]
  pastor access LOGIN --repo REPO [--repo REPO ...] --hub URL --token-file FILE --as NAME
  pastor sharing on|off --hub URL --token-file FILE --as NAME

This laptop's daemon, one per person:
  pastor daemon --hub URL --owner NAME [--token-file FILE] [--port N] [--space SPACE] [--linger-s S]
  pastor daemon stop
  pastor status
  pastor send --to WHO --text TEXT [--act ACT] [--urgency interrupt|normal|low] [--in-reply-to ID] [--thread ID]
  pastor takeover stop TASK
  pastor suggestions [--repo REPO] | accept ID [--note TEXT] | decline ID --reason TEXT
  pastor doctor

Connect a project to the daemon (in the project's folder):
  pastor install claude [--hooks http|command] [--allow-resume] [--allow-takeovers] [--no-answers] [--give G] [--pre-push] [--remove]
  pastor install codex [--yes | --inline] [--pre-push] [--remove]
  pastor codex [CODEX ARGS...]

What the harness and git run (pastor install sets them up):
  pastor hook session|stop|pre|post|linger|rewake|statusline [--daemon URL] [--harness H] [--key-file F] [--command CMD]
  pastor pre-push [--daemon URL] [--key-file F] [REMOTE [URL]]
  pastor mcp [--daemon URL] [--harness claude-code|codex] [--key-file F]

  pastor version

The daemon and its commands read PASTOR_HOME (default ~/.pastor). A command finds the running daemon there, or
at PASTOR_DAEMON_URL, or at --daemon URL.
`

func main() {
	if len(os.Args) < 2 {
		fmt.Print(guide)
		return
	}
	var err error
	switch os.Args[1] {
	case "serve":
		err = serve(os.Args[2:])
	case "mcp":
		err = mcp(os.Args[2:])
	case "install":
		err = installCommand(os.Args[2:])
	case "doctor":
		os.Exit(doctor())
	case "codex":
		var code int
		if code, err = codexCommand(os.Args[2:]); err == nil {
			os.Exit(code)
		}
	case "invite", "join", "access", "sharing":
		err = networkCommand(os.Args[1], os.Args[2:])
	case "daemon", "send", "status", "takeover", "suggestions", "hook", "pre-push":
		var code int
		code, err = laptop(os.Args[1], os.Args[2:])
		if err == nil {
			os.Exit(code)
		}
	case "version", "--version":
		fmt.Println(version)
	case "help", "-h", "--help":
		fmt.Print(usage)
	default:
		fmt.Fprintf(os.Stderr, "pastor: unknown command %q\n  Run pastor for how to get started, or pastor help for every command.\n", os.Args[1])
		os.Exit(2)
	}
	if err != nil {
		var pe *platform.Error
		var down *client.Down
		if errors.As(err, &down) {
			fmt.Fprintf(os.Stderr, "pastor: %s\n  %s\n", down.Error(), down.Hint())
		} else if errors.As(err, &pe) {
			fmt.Fprintf(os.Stderr, "pastor: %s\n", pe.Message)
			if pe.Hint != "" {
				fmt.Fprintf(os.Stderr, "  %s\n", pe.Hint)
			}
		} else {
			fmt.Fprintf(os.Stderr, "pastor: %v\n", err)
		}
		os.Exit(1)
	}
}

func env(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

func serve(args []string) error {
	home := client.Home()
	port, _ := strconv.Atoi(env("PASTOR_PORT", env("PORT", "8787")))
	fs := flag.NewFlagSet("serve", flag.ExitOnError)
	db := fs.String("db", env("PASTOR_DB", home+"/hub.db"), "hub SQLite file (PASTOR_DB)")
	bind := fs.String("bind", env("PASTOR_BIND", "127.0.0.1"), "address to listen on (PASTOR_BIND)")
	fs.IntVar(&port, "port", port, "port, 0 for a free one (PASTOR_PORT or PORT)")
	tokens := fs.String("bootstrap-owner-tokens", "", "write an owner and a frontend token for each of PASTOR_OWNERS to FILE")
	boardURL := fs.String("board", os.Getenv("PASTOR_BOARD_URL"), "mirror the hub onto this Board, such as https://herdctrl.com/api/board (PASTOR_BOARD_URL)")
	fs.Parse(args)
	d, err := store.Open(*db)
	if err != nil {
		return err
	}
	defer d.Close()
	if *tokens != "" {
		var owners []string
		for _, o := range strings.Split(os.Getenv("PASTOR_OWNERS"), ",") {
			if o = strings.TrimSpace(o); o != "" {
				owners = append(owners, o)
			}
		}
		if len(owners) == 0 {
			return platform.Errorf("invalid_input", "Set PASTOR_OWNERS=jesus,jan.", "--bootstrap-owner-tokens needs PASTOR_OWNERS")
		}
		if _, err := hub.BootstrapOwners(d, *tokens, owners); err != nil {
			return err
		}
	}
	h := hub.New(d)
	components.Register(h)
	url, ln, err := h.Listen(fmt.Sprintf("%s:%d", *bind, port))
	if err != nil {
		return err
	}
	fmt.Println(url)
	if *boardURL != "" {
		token := strings.TrimSpace(os.Getenv("PASTOR_BOARD_TOKEN"))
		if token == "" {
			return platform.Errorf("invalid_input", "Set PASTOR_BOARD_TOKEN to a Board token whose owner may manage every channel.",
				"--board needs PASTOR_BOARD_TOKEN")
		}
		b := &board.Bridge{Hub: h, Board: &board.Client{URL: *boardURL, Token: token}}
		go b.Run(context.Background())
	}
	return h.Serve(ln, time.Second)
}
