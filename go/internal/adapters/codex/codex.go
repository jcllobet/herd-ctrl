// Package codex is the Codex adapter's reach into a running Codex: the app-server's JSON-RPC, over the unix
// socket of the app-server pastor codex starts (which the person's Codex TUI shares), or over the stdio of one
// the daemon starts. Through it the daemon steers a running turn with a message, starts a turn in an idle
// thread to wake it, and resumes a closed thread for one turn. Codex's hooks do the rest, as for Claude Code.
package codex

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"iter"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters"
)

type M = map[string]any

const (
	Steer  = "steer"
	Resume = "resume"
	// callLimit bounds one request; turnLimit bounds a turn the daemon started and waits on.
	callLimit = 10 * time.Second
	turnLimit = 30 * time.Minute
)

// Binary is the codex command, falling back to the bare name for the error a missing CLI gives.
func Binary() string {
	if found := adapters.CLI("codex"); found != "" {
		return found
	}
	return "codex"
}

// Socket is where the app-server for a Pastor home listens: under /tmp, the same for every process whatever
// its TMPDIR, and short, since a unix socket's path is limited to about a hundred bytes.
func Socket(home string) string {
	sum := sha256.Sum256([]byte(home))
	return filepath.Join("/tmp", fmt.Sprintf("pastor-%d", os.Getuid()), hex.EncodeToString(sum[:6])+".sock")
}

type transport interface {
	Write([]byte) error
	Read() ([]byte, error)
	Close() error
}

// lines is JSON-RPC as one message per line over a child's stdio.
type lines struct {
	in  io.WriteCloser
	out *bufio.Reader
	cmd *exec.Cmd
}

func (l *lines) Write(b []byte) error { _, err := l.in.Write(append(b, '\n')); return err }

func (l *lines) Read() ([]byte, error) {
	for {
		line, err := l.out.ReadBytes('\n')
		if len(strings.TrimSpace(string(line))) > 0 {
			return line, nil
		}
		if err != nil {
			return nil, err
		}
	}
}

func (l *lines) Close() error {
	l.in.Close()
	syscall.Kill(-l.cmd.Process.Pid, syscall.SIGKILL)
	l.cmd.Wait()
	return nil
}

// Client is one JSON-RPC connection to an app-server.
type Client struct {
	t       transport
	mu      sync.Mutex
	next    int
	waiting map[string]chan M
	notes   chan M
	done    chan struct{}
	PID     int
}

func newClient(t transport) *Client {
	c := &Client{t: t, waiting: map[string]chan M{}, notes: make(chan M, 1024), done: make(chan struct{})}
	go c.readLoop()
	return c
}

// Dial connects to the app-server listening at sock.
func Dial(sock string) (*Client, error) {
	ws, err := dialWS(sock)
	if err != nil {
		return nil, err
	}
	c := newClient(ws)
	if err := c.initialize(); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}

// Spawn starts an app-server on stdio in cwd, its own process group so closing it ends every child.
func Spawn(cwd string) (*Client, error) {
	cmd := exec.Command(Binary(), "app-server")
	cmd.Dir = cwd
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	in, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	c := newClient(&lines{in: in, out: bufio.NewReaderSize(out, 1<<20), cmd: cmd})
	c.PID = cmd.Process.Pid
	if err := c.initialize(); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}

func (c *Client) initialize() error {
	if _, err := c.Call("initialize", M{"clientInfo": M{"name": "pastor", "title": "Pastor", "version": "1"}}); err != nil {
		return err
	}
	return c.send(M{"method": "initialized"})
}

func (c *Client) send(m M) error {
	raw, err := json.Marshal(m)
	if err != nil {
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t.Write(raw)
}

func (c *Client) readLoop() {
	defer close(c.done)
	for {
		raw, err := c.t.Read()
		if err != nil {
			return
		}
		var m M
		if json.Unmarshal(raw, &m) != nil {
			continue
		}
		if _, isRequest := m["method"]; isRequest {
			if _, hasID := m["id"]; !hasID {
				select {
				case c.notes <- m:
				default:
				}
			}
			continue
		}
		c.mu.Lock()
		ch := c.waiting[fmt.Sprint(m["id"])]
		delete(c.waiting, fmt.Sprint(m["id"]))
		c.mu.Unlock()
		if ch != nil {
			ch <- m
		}
	}
}

// Call sends one request and waits for its answer.
func (c *Client) Call(method string, params M) (M, error) {
	c.mu.Lock()
	c.next++
	id := c.next
	ch := make(chan M, 1)
	c.waiting[fmt.Sprint(id)] = ch
	c.mu.Unlock()
	if err := c.send(M{"id": id, "method": method, "params": params}); err != nil {
		return nil, err
	}
	select {
	case m := <-ch:
		if e, ok := m["error"].(M); ok {
			return nil, fmt.Errorf("%s: %v", method, e["message"])
		}
		result, _ := m["result"].(M)
		return result, nil
	case <-c.done:
		return nil, fmt.Errorf("%s: the app-server closed the connection", method)
	case <-time.After(callLimit):
		return nil, fmt.Errorf("%s: no answer in %s", method, callLimit)
	}
}

func (c *Client) Close() error { return c.t.Close() }

func input(text string) []any {
	return []any{M{"type": "text", "text": text, "text_elements": []any{}}}
}

// state reads a thread's status on the app-server (notLoaded, idle, active or systemError) and its running
// turn's id.
func (c *Client) state(thread string) (string, string, error) {
	read, err := c.Call("thread/read", M{"threadId": thread, "includeTurns": true})
	if err != nil {
		return "", "", err
	}
	t, _ := read["thread"].(M)
	status, _ := t["status"].(M)
	kind, _ := status["type"].(string)
	running := ""
	for _, turn := range asList(t["turns"]) {
		if tm, _ := turn.(M); tm["status"] == "inProgress" {
			running, _ = tm["id"].(string)
		}
	}
	return kind, running, nil
}

func asList(v any) []any { l, _ := v.([]any); return l }

// Live says whether the app-server at sock has thread loaded, so the daemon can reach a session that is still
// open in a Codex that pastor codex started.
func Live(sock, thread string) bool {
	c, err := Dial(sock)
	if err != nil {
		return false
	}
	defer c.Close()
	kind, _, err := c.state(thread)
	return err == nil && (kind == "idle" || kind == "active")
}

// Wake hands text to a Codex session: it steers the running turn of a thread open in the shared app-server,
// starts a turn there when the thread is idle, or, for a closed thread, resumes it for one turn in an
// app-server of its own. It returns how the text went in (steer or resume) and the turn to follow.
func Wake(sock string, id adapters.Identity, text string) (string, *adapters.Turn, error) {
	if c, err := Dial(sock); err == nil {
		kind, running, err := c.state(id.SessionID)
		switch {
		case err == nil && kind == "active" && running != "":
			_, err = c.Call("turn/steer", M{"threadId": id.SessionID, "expectedTurnId": running, "input": input(text)})
			c.Close()
			return Steer, &adapters.Turn{Events: func(func(map[string]any) bool) {}}, err
		case err == nil && kind == "idle":
			turn, err := c.startTurn(id.SessionID, text)
			return Resume, turn, err
		}
		c.Close()
	}
	c, err := Spawn(id.Cwd)
	if err != nil {
		return "", nil, err
	}
	if _, err := c.Call("thread/resume", M{"threadId": id.SessionID, "cwd": id.Cwd, "approvalPolicy": "never",
		"excludeTurns": true}); err != nil {
		c.Close()
		return "", nil, err
	}
	turn, err := c.startTurn(id.SessionID, text)
	return Resume, turn, err
}

// startTurn starts a turn with text and follows it: its events end when the turn completes, the app-server
// goes away, or the turn runs past its limit; the connection closes with them.
func (c *Client) startTurn(thread, text string) (*adapters.Turn, error) {
	started, err := c.Call("turn/start", M{"threadId": thread, "input": input(text)})
	if err != nil {
		c.Close()
		return nil, err
	}
	turnID, _ := asMap(started["turn"])["id"].(string)
	return &adapters.Turn{PID: c.PID, Events: c.follow(thread, turnID)}, nil
}

func asMap(v any) M { m, _ := v.(M); return m }

func (c *Client) follow(thread, turnID string) iter.Seq[map[string]any] {
	return func(yield func(map[string]any) bool) {
		defer c.Close()
		limit := time.After(turnLimit)
		for {
			select {
			case note := <-c.notes:
				params := asMap(note["params"])
				if !yield(note) {
					return
				}
				if note["method"] == "turn/completed" && params["threadId"] == thread &&
					(turnID == "" || asMap(params["turn"])["id"] == turnID) {
					return
				}
			case <-c.done:
				return
			case <-limit:
				return
			}
		}
	}
}

// Launch runs the person's Codex with its TUI on the app-server at sock, first starting that app-server, in the
// background and logging to logFile, when none listens there. The daemon reaches the sessions it holds.
func Launch(sock, logFile string, args []string, stdin io.Reader, stdout, stderr io.Writer) (int, error) {
	if c, err := Dial(sock); err == nil {
		c.Close()
	} else if err := serve(sock, logFile); err != nil {
		return 1, err
	}
	cmd := exec.Command(Binary(), append([]string{"--remote", "unix://" + sock}, args...)...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = stdin, stdout, stderr
	err := cmd.Run()
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return exit.ExitCode(), nil
	}
	return 0, err
}

func serve(sock, logFile string) error {
	if err := os.MkdirAll(filepath.Dir(sock), 0o700); err != nil {
		return err
	}
	os.Remove(sock)
	log, err := os.OpenFile(logFile, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer log.Close()
	cmd := exec.Command(Binary(), "app-server", "--listen", "unix://"+sock)
	cmd.Stdout, cmd.Stderr = log, log
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("cannot start %s app-server: %w", Binary(), err)
	}
	go cmd.Wait()
	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		if c, err := Dial(sock); err == nil {
			c.Close()
			return nil
		}
		time.Sleep(50 * time.Millisecond)
	}
	return fmt.Errorf("the Codex app-server did not listen on %s within 15 s; its log is %s", sock, logFile)
}
