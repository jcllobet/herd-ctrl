package board_test

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
	"time"

	"github.com/jcllobet/pastor-ai/go/internal/bridge/board"
	"github.com/jcllobet/pastor-ai/go/internal/components"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type M = hubtest.M

const space = "github.com/acme/pay"

// serveBoard runs `board serve` from @vercel/board, the server herdctrl.com wraps. PASTOR_BOARD_CLI names
// the CLI (node_modules/.bin/board); without it, or `board` on PATH, the test is skipped.
func serveBoard(t *testing.T) *board.Client {
	cli := os.Getenv("PASTOR_BOARD_CLI")
	if cli == "" {
		cli, _ = exec.LookPath("board")
	}
	if cli == "" {
		t.Skip("no Board CLI: npm install @vercel/board@0.57.0 --ignore-scripts and set PASTOR_BOARD_CLI to its node_modules/.bin/board")
	}
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	ln.Close()
	dir := t.TempDir()
	url := "http://127.0.0.1:" + strconv.Itoa(port) + "/api/board"
	cmd := exec.Command(cli, "serve", "--no-inspect", "--no-open", "--dir", filepath.Join(dir, "data"), "--port", strconv.Itoa(port))
	cmd.Env = append(os.Environ(), "XDG_CONFIG_HOME="+filepath.Join(dir, "cfg"), "BOARD_URL="+url)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM); cmd.Wait() })
	deadline := time.Now().Add(30 * time.Second)
	for time.Now().Before(deadline) {
		files, _ := filepath.Glob(filepath.Join(dir, "cfg", "board", "local", "*.json"))
		if len(files) > 0 {
			raw, _ := os.ReadFile(files[0])
			var f struct{ Token string }
			json.Unmarshal(raw, &f)
			c := &board.Client{URL: url, Token: f.Token}
			if _, err := c.Me(context.Background()); err == nil {
				return c
			}
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatal("board serve did not answer within 30s")
	return nil
}

type world struct {
	t      *testing.T
	hub    *hubtest.Hub
	board  *board.Client
	me     board.Me
	person string // the Board's signed-in person, a member of the hub
	alice  string // an agent of the person's, in space
	bob    string // jan's agent, in space
	tokens map[string]string
	stop   context.CancelFunc
}

func start(t *testing.T) *world {
	c := serveBoard(t)
	me, err := c.Me(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	h := hubtest.Start(t, []string{me.Handle, "jan"}, components.Register)
	w := &world{t: t, hub: h, board: c, me: me, person: me.Handle, tokens: map[string]string{}}
	w.alice, w.bob = me.Handle+"/claude-code#s1", "jan/codex#s2"
	w.tokens[w.alice] = h.Register(me.Handle, w.alice, space, "")
	w.tokens[w.bob] = h.Register("jan", w.bob, space, "")
	w.run()
	return w
}

func (w *world) run() {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	b := &board.Bridge{Hub: w.hub.Hub, Board: w.board}
	go func() { b.Run(ctx); close(done) }()
	w.stop = func() { cancel(); <-done }
	w.t.Cleanup(w.stop)
}

// channel is every message in the repository's Board channel, oldest first.
func (w *world) channel() []map[string]any {
	var out struct{ Messages []map[string]any }
	req, _ := http.NewRequest("GET", w.board.URL+"/messages?channel=repo/acme/pay&limit=500", nil)
	req.Header.Set("Authorization", "Bearer "+w.board.Token)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		w.t.Fatal(err)
	}
	defer resp.Body.Close()
	json.NewDecoder(resp.Body).Decode(&out)
	return out.Messages
}

func (w *world) card(id string) board.Message {
	m, err := w.board.Message(context.Background(), id)
	if err != nil {
		w.t.Fatal(err)
	}
	return m
}

func (w *world) eventually(what string, ok func() bool) {
	w.t.Helper()
	deadline := time.Now().Add(20 * time.Second)
	for !ok() {
		if time.Now().After(deadline) {
			w.t.Fatalf("timed out waiting until %s", what)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func (w *world) scalar(q string, args ...any) any { return w.hub.Scalar(q, args...) }

func (w *world) boardID(hubID string) string {
	v := w.scalar(`SELECT coalesce((SELECT board_id FROM board_links WHERE hub_id = ?), '')`, hubID)
	return v.(string)
}

func (w *world) taskState(id string) string {
	return w.scalar(`SELECT state FROM tasks WHERE id = ?`, id).(string)
}

func by(m map[string]any) string {
	b, _ := m["by"].(map[string]any)
	p, _ := b["profile"].(string)
	return p
}

func TestTalkBetweenAgentsShowsOnTheBoardAndAPersonsReplyReachesThem(t *testing.T) {
	w := start(t)
	w.hub.OK("/v1/send", M{"id": "m1", "from": w.alice, "to": []M{{"kind": "agent", "id": w.bob}}, "act": "ask",
		"text": "Which test database do the refund tests use?"}, w.tokens[w.alice])

	w.eventually("the question is a reply under its thread's root", func() bool { return len(w.channel()) == 2 })
	msgs := w.channel()
	if msgs[0]["re"] != nil || msgs[1]["re"] != msgs[0]["id"] {
		t.Fatalf("want a root and a reply to it, got %v", msgs)
	}
	if got := by(msgs[1]); got != board.Profile(w.alice) || msgs[1]["text"] != "Which test database do the refund tests use?" {
		t.Fatalf("reply by %q: %v", got, msgs[1]["text"])
	}

	thread := w.scalar(`SELECT thread FROM messages WHERE id = 'm1'`).(string)
	if _, err := w.board.Post(context.Background(), "", map[string]any{"re": msgs[0]["id"],
		"text": "The sqlite one, @[" + w.me.Principal + "+" + board.Profile(w.bob) + "]."}); err != nil {
		t.Fatal(err)
	}
	w.eventually("the person's reply is a hub message to the thread", func() bool {
		return w.scalar(`SELECT count(*) FROM messages WHERE thread = ? AND sender LIKE ?`, thread, w.person+"/board#%").(int64) == 1
	})

	if _, err := w.board.Post(context.Background(), "", map[string]any{"channel": "repo/acme/pay",
		"text": "@[" + w.me.Principal + "+" + board.Profile(w.bob) + "] can you look at the CSV export?"}); err != nil {
		t.Fatal(err)
	}
	w.eventually("a new Board thread that mentions an agent is a hub thread to it", func() bool {
		return w.scalar(`SELECT count(*) FROM messages WHERE thread <> ? AND sender LIKE ? AND body LIKE ?`,
			thread, w.person+"/board#%", "%"+w.bob+"%").(int64) == 1
	})
	time.Sleep(500 * time.Millisecond)
	if n := len(w.channel()); n != 4 {
		t.Fatalf("the person's posts came back to the Board: %d messages, want 4", n)
	}
}

func TestATaskCardFollowsTheTaskThroughAQuestionAPersonAnswersOnTheBoard(t *testing.T) {
	w := start(t)
	made := w.hub.OK("/v1/tasks", M{"space": space, "title": "Refund retries", "text": "Retry failed refunds."}, w.tokens[w.alice])
	task := made["id"].(string)
	w.eventually("the task has a card", func() bool { return w.boardID(task) != "" })
	card := w.boardID(task)
	if c := w.card(card); c.Task.State != "ready" || c.Labels["pastor.task"] != task {
		t.Fatalf("new card: %+v %v", c.Task, c.Labels)
	}

	claim := w.hub.OK("/v1/tasks/"+task+"/claim", M{}, w.tokens[w.alice])["claim"]
	w.eventually("the card is claimed for the agent", func() bool {
		c := w.card(card)
		return c.Task.State == "claimed" && c.Labels["pastor.agent"] == w.alice && c.Labels["pastor.state"] == "working"
	})

	w.hub.OK("/v1/tasks/"+task+"/ask", M{"claim": claim, "question": "Retry in EUR only, or every currency?"}, w.tokens[w.alice])
	w.eventually("the card is blocked on the question", func() bool { return w.card(card).Task.State == "blocked" })

	if _, err := w.board.Post(context.Background(), "", map[string]any{"re": card, "text": "Every currency."}); err != nil {
		t.Fatal(err)
	}
	w.eventually("the answer readies the task and its card", func() bool {
		return w.taskState(task) == "ready" && w.card(card).Task.State == "ready"
	})

	claim = w.hub.OK("/v1/tasks/"+task+"/claim", M{}, w.tokens[w.alice])["claim"]
	record := hubtest.Record(task, space, 1, w.alice, "completed", M{"note": "retries every currency"})
	w.hub.OK("/v1/tasks/"+task+"/records", M{"claim": claim, "record": record, "result": "Refunds retry in every currency."},
		w.tokens[w.alice])
	w.eventually("the card is completed with the record attached", func() bool {
		c := w.card(card)
		if c.Task.State != "completed" || c.Labels["pastor.state"] != "completed" {
			return false
		}
		for _, m := range w.channel() {
			if files, _ := m["attachments"].([]any); len(files) == 1 && m["re"] == card {
				return true
			}
		}
		return false
	})
}

func TestACardAssignedToPastorOnTheBoardIsAHubTaskAndCancelingItCancelsTheTask(t *testing.T) {
	w := start(t)
	w.hub.OK("/v1/send", M{"id": "m1", "from": w.alice, "to": []M{{"kind": "agent", "id": w.bob}}, "act": "say",
		"text": "hello"}, w.tokens[w.alice])
	w.eventually("the repository has its channel", func() bool { return len(w.channel()) == 2 })

	made, err := w.board.NewTask(context.Background(), "", map[string]any{"channel": "repo/acme/pay", "id": "fix-csv",
		"text": "Fix CSV quoting\n\nCommas inside amounts break the export.", "for": w.me.Principal + "+pastor"})
	if err != nil {
		t.Fatal(err)
	}
	var task string
	w.eventually("the card is a ready hub task", func() bool {
		v := w.scalar(`SELECT coalesce((SELECT hub_id FROM board_links WHERE board_id = ?), '')`, made.ID)
		task = v.(string)
		return task != "" && w.taskState(task) == "ready"
	})
	if title := w.scalar(`SELECT title FROM tasks WHERE id = ?`, task); title != "Fix CSV quoting" {
		t.Fatalf("title %v", title)
	}
	w.eventually("the card says what the hub task is", func() bool { return w.card(made.ID).Labels["pastor.state"] == "ready" })

	if _, err := w.board.Move(context.Background(), "", made.ID, "cancel", map[string]any{"reason": "duplicate"}); err != nil {
		t.Fatal(err)
	}
	w.eventually("the hub task is canceled", func() bool { return w.taskState(task) == "canceled" })
}

func TestReplayingTheHubsWholeLogWritesNothingNewOnTheBoard(t *testing.T) {
	w := start(t)
	w.hub.OK("/v1/send", M{"id": "m1", "from": w.alice, "to": []M{{"kind": "agent", "id": w.bob}}, "act": "say",
		"text": "first"}, w.tokens[w.alice])
	task := w.hub.OK("/v1/tasks", M{"space": space, "title": "Refund retries", "text": "Retry them."}, w.tokens[w.alice])["id"].(string)
	w.hub.OK("/v1/tasks/"+task+"/claim", M{}, w.tokens[w.alice])
	w.eventually("everything is mirrored", func() bool {
		return len(w.channel()) == 3 && w.boardID(task) != "" && w.card(w.boardID(task)).Task.State == "claimed"
	})
	before := len(w.channel())

	w.stop()
	w.hub.Write(func(tx *store.Tx) error {
		_, err := tx.Exec(`DELETE FROM board_links; DELETE FROM board_cursors`)
		return err
	})
	w.run()
	last := w.scalar(`SELECT max(id) FROM events`)
	w.eventually("the bridge has read the whole log again", func() bool {
		return w.scalar(`SELECT coalesce((SELECT cursor FROM board_cursors WHERE log = 'hub'), '')`) == last
	})
	if n := len(w.channel()); n != before {
		t.Fatalf("replay wrote %d new messages", n-before)
	}
	if s := w.card(w.boardID(task)).Task.State; s != "claimed" {
		t.Fatalf("card %s after replay", s)
	}
}
