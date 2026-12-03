// Package codextest is a stand-in for the codex command, for tests: an app-server that speaks the JSON-RPC the
// daemon uses (on a unix socket as WebSocket, or on stdio), and a TUI that opens a thread on it. Each test
// binary runs it from TestMain when started as "<binary> fake-codex ...", and Stub puts a codex on PATH that
// starts it. No model runs: a turn completes on its own unless the box holds it.
package codextest

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/adapters/codex"
)

type M = map[string]any

// Stub writes a codex into dir that runs this test binary as the fake, recording into box, and returns its path.
func Stub(t *testing.T, dir, box string) string {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "codex")
	script := fmt.Sprintf("#!/bin/sh\nCODEX_BOX=%q exec %q fake-codex \"$@\"\n", box, self)
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { StopServers(box) })
	return path
}

// StopServers ends every app-server the fake started for box.
func StopServers(box string) {
	pids, _ := filepath.Glob(filepath.Join(box, "server-*.pid"))
	for _, p := range pids {
		var pid int
		raw, _ := os.ReadFile(p)
		if _, err := fmt.Sscan(string(raw), &pid); err == nil && pid > 0 {
			syscall.Kill(pid, syscall.SIGKILL)
		}
		os.Remove(p)
	}
}

// Requests lists what the fake app-servers for box were asked, oldest first.
func Requests(box string) []M {
	raw, _ := os.ReadFile(filepath.Join(box, "requests.jsonl"))
	var out []M
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var m M
		if json.Unmarshal([]byte(line), &m) == nil {
			out = append(out, m)
		}
	}
	return out
}

// Called lists the params of the requests to method.
func Called(box, method string) []M {
	var out []M
	for _, r := range Requests(box) {
		if r["method"] == method {
			p, _ := r["params"].(M)
			out = append(out, p)
		}
	}
	return out
}

// Main runs the fake codex with args and returns its exit code.
func Main(args []string) int {
	box := os.Getenv("CODEX_BOX")
	logLine(box, "argv.jsonl", M{"argv": args, "cwd": cwd()})
	switch {
	case len(args) >= 3 && args[0] == "app-server" && args[1] == "--listen":
		return listen(box, strings.TrimPrefix(args[2], "unix://"))
	case len(args) == 1 && args[0] == "app-server":
		return stdio(box)
	case len(args) >= 2 && args[0] == "--remote":
		return tui(strings.TrimPrefix(args[1], "unix://"))
	}
	fmt.Fprintf(os.Stderr, "fake codex: unknown arguments %q\n", args)
	return 2
}

func cwd() string { d, _ := os.Getwd(); return d }

var logMu sync.Mutex

func logLine(box, name string, v any) {
	if box == "" {
		return
	}
	logMu.Lock()
	defer logMu.Unlock()
	raw, _ := json.Marshal(v)
	f, err := os.OpenFile(filepath.Join(box, name), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return
	}
	defer f.Close()
	f.Write(append(raw, '\n'))
}

type conn interface {
	Read() ([]byte, error)
	Write([]byte) error
}

type turn struct {
	ID     string `json:"id"`
	Status string `json:"status"`
}

type thread struct {
	id, cwd string
	loaded  bool
	turns   []*turn
}

// server is one fake app-server: its threads, shared by every connection.
type server struct {
	box     string
	mu      sync.Mutex
	threads map[string]*thread
	conns   map[conn]*sync.Mutex
	n       int
}

func newServer(box string) *server {
	return &server{box: box, threads: map[string]*thread{}, conns: map[conn]*sync.Mutex{}}
}

func (s *server) send(c conn, m M) {
	s.mu.Lock()
	lock := s.conns[c]
	s.mu.Unlock()
	if lock == nil {
		return
	}
	raw, _ := json.Marshal(m)
	lock.Lock()
	c.Write(raw)
	lock.Unlock()
}

func (s *server) broadcast(m M) {
	s.mu.Lock()
	var all []conn
	for c := range s.conns {
		all = append(all, c)
	}
	s.mu.Unlock()
	for _, c := range all {
		s.send(c, m)
	}
}

func (s *server) serve(c conn) {
	s.mu.Lock()
	s.conns[c] = &sync.Mutex{}
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		delete(s.conns, c)
		s.mu.Unlock()
	}()
	for {
		raw, err := c.Read()
		if err != nil {
			return
		}
		var m M
		if json.Unmarshal(raw, &m) != nil {
			continue
		}
		method, _ := m["method"].(string)
		params, _ := m["params"].(M)
		id, hasID := m["id"]
		logLine(s.box, "requests.jsonl", M{"method": method, "params": params})
		if !hasID {
			continue
		}
		result, problem := s.answer(method, params)
		if problem != "" {
			s.send(c, M{"id": id, "error": M{"code": -32600, "message": problem}})
			continue
		}
		s.send(c, M{"id": id, "result": result})
		if method == "turn/start" && !held(s.box) {
			go s.complete(params["threadId"].(string), result["turn"].(M)["id"].(string))
		}
	}
}

func held(box string) bool {
	_, err := os.Stat(filepath.Join(box, "hold"))
	return err == nil
}

func (s *server) view(t *thread) M {
	status := "notLoaded"
	if t.loaded {
		status = "idle"
		for _, tu := range t.turns {
			if tu.Status == "inProgress" {
				status = "active"
			}
		}
	}
	turns := []any{}
	for _, tu := range t.turns {
		turns = append(turns, M{"id": tu.ID, "status": tu.Status, "items": []any{}})
	}
	return M{"id": t.id, "cwd": t.cwd, "status": M{"type": status}, "turns": turns}
}

func (s *server) answer(method string, params M) (M, string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	threadID, _ := params["threadId"].(string)
	t := s.threads[threadID]
	switch method {
	case "initialize":
		return M{"userAgent": "fake-codex"}, ""
	case "thread/start":
		s.n++
		t = &thread{id: fmt.Sprintf("019a-fake-thread-%d-%d", os.Getpid(), s.n), loaded: true}
		t.cwd, _ = params["cwd"].(string)
		s.threads[t.id] = t
		return M{"thread": s.view(t)}, ""
	case "thread/resume":
		if t == nil {
			t = &thread{id: threadID}
			s.threads[threadID] = t
		}
		t.loaded = true
		t.cwd, _ = params["cwd"].(string)
		return M{"thread": s.view(t)}, ""
	case "thread/read":
		if t == nil {
			return M{"thread": s.view(&thread{id: threadID})}, ""
		}
		return M{"thread": s.view(t)}, ""
	case "turn/start":
		if t == nil || !t.loaded {
			return nil, "thread not loaded: " + threadID
		}
		tu := &turn{ID: fmt.Sprintf("turn-%d", len(t.turns)+1), Status: "inProgress"}
		t.turns = append(t.turns, tu)
		return M{"turn": M{"id": tu.ID, "status": tu.Status, "items": []any{}}}, ""
	case "turn/steer":
		if t == nil || len(t.turns) == 0 || t.turns[len(t.turns)-1].Status != "inProgress" ||
			t.turns[len(t.turns)-1].ID != params["expectedTurnId"] {
			return nil, "no active turn " + fmt.Sprint(params["expectedTurnId"])
		}
		return M{"turnId": t.turns[len(t.turns)-1].ID}, ""
	}
	return nil, "unknown method " + method
}

func (s *server) complete(threadID, turnID string) {
	time.Sleep(50 * time.Millisecond)
	s.mu.Lock()
	for _, tu := range s.threads[threadID].turns {
		if tu.ID == turnID {
			tu.Status = "completed"
		}
	}
	s.mu.Unlock()
	s.broadcast(M{"method": "item/completed", "params": M{"threadId": threadID, "turnId": turnID,
		"item": M{"type": "agentMessage", "id": "msg-1", "text": "done"}}})
	s.broadcast(M{"method": "turn/completed", "params": M{"threadId": threadID, "turn": M{"id": turnID, "status": "completed", "items": []any{}}}})
}

func listen(box, sock string) int {
	os.Remove(sock)
	ln, err := net.Listen("unix", sock)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	os.WriteFile(filepath.Join(box, fmt.Sprintf("server-%d.pid", os.Getpid())), []byte(fmt.Sprint(os.Getpid())), 0o644)
	s := newServer(box)
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT)
	go func() { <-stop; ln.Close() }()
	for {
		c, err := ln.Accept()
		if err != nil {
			return 0
		}
		go func() {
			ws, err := codex.AcceptWS(c)
			if err != nil {
				c.Close()
				return
			}
			s.serve(ws)
			c.Close()
		}()
	}
}

type stdioConn struct {
	r *bufio.Reader
	w io.Writer
}

func (c stdioConn) Read() ([]byte, error) { return c.r.ReadBytes('\n') }

func (c stdioConn) Write(b []byte) error { _, err := c.w.Write(append(b, '\n')); return err }

func stdio(box string) int {
	newServer(box).serve(stdioConn{bufio.NewReader(os.Stdin), os.Stdout})
	return 0
}

// tui is the person's Codex on the shared app-server: it opens a thread in its folder, prints the thread's id,
// and stays until its input ends.
func tui(sock string) int {
	c, err := codex.Dial(sock)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	defer c.Close()
	started, err := c.Call("thread/start", M{"cwd": cwd()})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	fmt.Println(started["thread"].(M)["id"])
	io.Copy(io.Discard, os.Stdin)
	return 0
}
