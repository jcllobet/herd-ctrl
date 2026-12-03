// Package negotiator answers decisions for this laptop's party sessions: it works out whose move it is from what
// was said, asks a small model run (claude -p or codex exec) for one act in the owner's interest, and refuses to
// send an act that gives away a line the owner marked private. The daemon plugs it in with SetNegotiator.
package negotiator

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// Memory is what one party heard and said in one decision, kept for when the hub cannot show the thread.
type Memory struct{ path string }

var memoryMu sync.Mutex

func NewMemory(home, agent, decision string) Memory {
	sum := sha256.Sum256([]byte(agent + "\n" + decision))
	return Memory{filepath.Join(home, "negotiator", hex.EncodeToString(sum[:])[:24]+".jsonl")}
}

func (m Memory) Add(s Said) {
	memoryMu.Lock()
	defer memoryMu.Unlock()
	if os.MkdirAll(filepath.Dir(m.path), 0o700) != nil {
		return
	}
	f, err := os.OpenFile(m.path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	if s.Data == nil {
		s.Data = []any{}
	}
	f.WriteString(encode(s) + "\n")
}

func (m Memory) Said() []Said {
	memoryMu.Lock()
	defer memoryMu.Unlock()
	f, err := os.Open(m.path)
	if err != nil {
		return nil
	}
	defer f.Close()
	var out []Said
	seen := map[string]bool{}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 16<<20)
	for sc.Scan() {
		var s Said
		if json.Unmarshal(sc.Bytes(), &s) != nil || seen[s.ID] {
			continue
		}
		seen[s.ID] = true
		out = append(out, s)
	}
	return out
}

func heard(event M) *Said {
	data := obj(event["data"])
	if str(event["type"]) != "decision.act" || str(data["message"]) == "" || !contract.Acts[str(data["act"])] {
		return nil
	}
	return &Said{str(data["message"]), str(event["actor"]), str(data["act"]), str(data["text"]), list(data["data"])}
}

func fromThread(shown M) []Said {
	var out []Said
	for _, item := range list(shown["messages"]) {
		m := obj(item)
		if contract.Acts[str(m["act"])] {
			out = append(out, Said{str(m["id"]), str(m["from"]), str(m["act"]), str(m["text"]), list(m["data"])})
		}
	}
	return out
}

// Negotiator decides the next act of a party session, with its memory and budget in home.
type Negotiator struct{ Home string }

// Next is the daemon's NextAct: the envelope of the party's next act in decision, or nil when it is not its
// move or no usable answer came back.
func (n Negotiator) Next(decision, context M) (M, error) {
	me, owner := str(context["agent"]), str(context["owner"])
	memory := NewMemory(n.Home, me, str(decision["id"]))
	if h := heard(obj(context["event"])); h != nil && h.By != me {
		memory.Add(*h)
	}
	shown := obj(context["thread"])
	if d := obj(shown["decision"]); len(shown) > 0 && d != nil {
		decision = d
	}
	said := memory.Said()
	if len(shown) > 0 {
		said = fromThread(shown)
	}
	move := TurnOf(decision, said, me)
	if len(move.Acts) == 0 {
		return nil, nil
	}
	cwd := str(context["cwd"])
	if cwd == "" {
		cwd = n.Home
	}
	ownerFile := ReadOwner([]string{filepath.Join(n.Home, "owner.md"), filepath.Join(cwd, ".pastor", "owner.md")})
	topic := str(obj(shown["thread"])["topic"])
	standing := texts(decision["standing"])
	prompt := Build(Prompt{Me: me, Owner: owner, Decision: decision, Turn: move, Said: said, OwnerFile: ownerFile,
		Session: Summary(str(context["transcript_path"])), Topic: topic})
	answer, ok := Ask(prompt, Schema(move, standing), owner, n.Home)
	var envelope M
	if ok {
		envelope = ReadAnswer(answer, move, me, str(decision["thread"]), standing)
	}
	if envelope == nil {
		reason := "unusable answer"
		if !ok {
			reason = "no answer"
		}
		platform.Log("negotiator.no_act", "agent", me, "decision", decision["id"], "acts", move.Acts, "reason", reason)
		return nil, nil
	}
	public := []string{ownerFile.Public, str(decision["question"]), topic}
	for _, s := range said {
		public = append(public, s.Text)
	}
	public = append(public, standing...)
	if Leak(ownerFile.Private, strings.Join(public, "\n"), envelope) != "" {
		platform.Log("negotiator.no_act", "agent", me, "decision", decision["id"], "act", envelope["act"],
			"reason", "the answer gave away a private line")
		return nil, nil
	}
	memory.Add(Said{str(envelope["id"]), me, str(envelope["act"]), str(envelope["text"]), list(envelope["data"])})
	platform.Log("negotiator.act", "agent", me, "decision", decision["id"], "act", envelope["act"])
	return envelope, nil
}
