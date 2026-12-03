package tasks

import (
	"bytes"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"unicode/utf8"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/events"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

// The limits of contract.records in the reference: a record within them is accepted, one past them refused.
const (
	inlineDiffBytes = 32 * 1024
	recordBytes     = 64 * 1024
	summaryFiles    = 20
	summaryNote     = 500
	recordHint      = "Build the record as spec/schemas/work_record@1.schema.json describes it."
)

var (
	recordMoves = map[string]string{"checkin": "CHECKIN", "completed": "COMPLETE", "paused": "PAUSE"}
	// landed is where a task stands once a record of each kind took effect.
	landed = map[string]map[string]bool{"completed": {"completed": true}, "paused": stopped, "checkin": running}
	drive  = regexp.MustCompile(`^[A-Za-z]:`)
	parts  = regexp.MustCompile(`[/\\]`)
)

// record is a work record as the agent sent it, checked against work_record@1 and the size limits.
type record struct {
	raw        []byte
	v          map[string]any
	seq        int64
	kind, note string
	reason     *string
	resetsAtMS *int64
	snapshot   *snapshotOf
}

// compactSize is the length of v as the reference's json.dumps(ensure_ascii=False, separators=(",", ":")) writes it.
func compactSize(v any) int {
	switch x := v.(type) {
	case nil:
		return 4
	case bool:
		if x {
			return 4
		}
		return 5
	case json.Number:
		return len(x)
	case string:
		n := 2
		for _, r := range x {
			switch {
			case r == '"' || r == '\\' || r == '\n' || r == '\r' || r == '\t' || r == '\b' || r == '\f':
				n += 2
			case r < 0x20:
				n += 6
			default:
				n += utf8.RuneLen(r)
			}
		}
		return n
	case []any:
		n := 1 + len(x)
		if len(x) == 0 {
			n = 2
		}
		for _, item := range x {
			n += compactSize(item)
		}
		return n
	case map[string]any:
		n := 1 + len(x)
		if len(x) == 0 {
			n = 2
		}
		for k, item := range x {
			n += compactSize(k) + 1 + compactSize(item)
		}
		return n
	}
	return 0
}

func outside(path string) bool {
	if strings.HasPrefix(path, "/") || strings.HasPrefix(path, "\\") || strings.HasPrefix(path, "~") || drive.MatchString(path) {
		return true
	}
	for _, p := range parts.Split(path, -1) {
		if p == ".." {
			return true
		}
	}
	return false
}

func list(v any) []map[string]any {
	items, _ := v.([]any)
	var out []map[string]any
	for _, item := range items {
		m, _ := item.(map[string]any)
		out = append(out, m)
	}
	return out
}

func checkPaths(v map[string]any) error {
	type named struct{ where, path string }
	var all []named
	for i, f := range list(v["files"]) {
		all = append(all, named{fmt.Sprintf("$.files[%d].path", i), f["path"].(string)})
	}
	for i, w := range list(v["withheld"]) {
		all = append(all, named{fmt.Sprintf("$.withheld[%d].path", i), w["path"].(string)})
	}
	for i, n := range list(v["intents"]) {
		all = append(all, named{fmt.Sprintf("$.intents[%d].file", i), n["file"].(string)})
	}
	for _, n := range all {
		if outside(n.path) {
			return platform.Errorf("invalid_input", "Name each file relative to the repository root, with no '..' and no leading '/'.",
				"%s: '%s' is outside the repository", n.where, n.path)
		}
	}
	return nil
}

// checkRecord is the reference's check_work_record.
func checkRecord(raw []byte) (*record, error) {
	decoded, err := contract.Decode(raw)
	if err != nil {
		return nil, platform.Errorf("invalid_input", recordHint, "$.record: %v", err)
	}
	if err := contract.Check("work_record@1", decoded); err != nil {
		return nil, err
	}
	v := decoded.(map[string]any)
	if size := compactSize(v); size > recordBytes {
		return nil, platform.Errorf("invalid_input", "Cut the inline diff to the first hunks of each file and set diff_truncated; the snapshot keeps the full diff.",
			"$: the work record is %d bytes, more than %d", size, recordBytes)
	}
	diff := v["diff"].(string)
	if len(diff) > inlineDiffBytes {
		return nil, platform.Errorf("invalid_input", "Keep the first hunks of each file, set diff_truncated, and leave the rest to the snapshot.",
			"$.diff: %d bytes, more than the %d inline", len(diff), inlineDiffBytes)
	}
	if !v["diff_truncated"].(bool) && platform.SHA256(diff) != v["diff_sha256"] {
		return nil, platform.Errorf("invalid_input", "diff_sha256 is the SHA-256 of the full unified diff, in hex.",
			"$.diff_sha256: does not match the diff")
	}
	r := &record{v: v, seq: contract.Int(v["seq"]), kind: v["kind"].(string), note: v["note"].(string)}
	if s, ok := v["reason"].(string); ok {
		r.reason = &s
	}
	if r.kind == "paused" && r.reason == nil {
		return nil, platform.Errorf("invalid_input", recordHint, "$.reason: a paused record says why it paused")
	}
	if err := checkPaths(v); err != nil {
		return nil, err
	}
	if n, ok := v["resets_at_ms"].(json.Number); ok {
		ms := contract.Int(n)
		r.resetsAtMS = &ms
	}
	if s, ok := v["snapshot"].(map[string]any); ok {
		r.snapshot = &snapshotOf{s["ref"].(string), s["commit"].(string), contract.Int(s["taken_at_ms"])}
	}
	var compact bytes.Buffer
	if err := json.Compact(&compact, raw); err != nil {
		return nil, err
	}
	r.raw = compact.Bytes()
	return r, nil
}

func repr(v any) string {
	if s, ok := v.(string); ok {
		return "'" + s + "'"
	}
	return fmt.Sprint(v)
}

// checkFields makes sure a record names its own task, repository and writer, and the next seq.
func checkFields(t *Task, agent string, r *record) error {
	for _, f := range []struct {
		field string
		want  any
	}{{"task", t.ID}, {"repo", t.Space}, {"agent", agent}, {"seq", t.RecordSeq + 1}} {
		got := r.v[f.field]
		if n, ok := got.(json.Number); ok {
			got = contract.Int(n)
		}
		if got != f.want {
			return platform.Errorf("invalid_input", "A record names its task, repository and writer, and its seq grows by one per record.",
				"$.record.%s: must be %s, got %s", f.field, repr(f.want), repr(got))
		}
	}
	return nil
}

// summary is what the record.posted event shows of a record, as work_record_summary@1: who, which task,
// the size of the change and its first files, never the diff itself.
func summary(v map[string]any) map[string]any {
	var added, removed int64
	shown := []map[string]any{}
	for i, f := range list(v["files"]) {
		added += contract.Int(f["added"])
		removed += contract.Int(f["removed"])
		if i < summaryFiles {
			shown = append(shown, map[string]any{"path": f["path"], "change": f["change"], "added": f["added"], "removed": f["removed"]})
		}
	}
	note := platform.Truncate(v["note"].(string), summaryNote)
	return map[string]any{"task": v["task"], "repo": v["repo"], "seq": v["seq"], "kind": v["kind"], "agent": v["agent"],
		"at_ms": v["at_ms"], "reason": v["reason"], "base": v["base"], "snapshot": v["snapshot"],
		"files_total": len(list(v["files"])), "added": added, "removed": removed, "files": shown,
		"withheld_total": len(list(v["withheld"])), "note": note, "note_cut": note != v["note"], "diff_bytes": len(v["diff"].(string)),
		"diff_sha256": v["diff_sha256"], "diff_truncated": v["diff_truncated"],
		"attachment": fmt.Sprintf("work_record-%d.json", contract.Int(v["seq"]))}
}

// postRecord keeps a checked record in the task's index and streams its summary.
func postRecord(tx *store.Tx, t *Task, r *record, author string) (map[string]any, error) {
	now := platform.NowMS()
	if _, err := tx.Exec(`INSERT INTO work_records(task, seq, kind, agent, body, claim_hash, posted_ms) VALUES (?, ?, ?, ?, ?, ?, ?)`,
		t.ID, r.seq, r.kind, author, string(r.raw), t.ClaimHash, now); err != nil {
		return nil, err
	}
	if _, err := tx.Exec(`UPDATE tasks SET record_seq = ?, updated_ms = ? WHERE id = ?`, r.seq, now, t.ID); err != nil {
		return nil, err
	}
	if r.snapshot != nil {
		if err := keepSnapshot(tx, t.ID, r.snapshot); err != nil {
			return nil, err
		}
	}
	if _, err := events.Append(tx, t.Space, "record.posted", author, t.ID, map[string]any{"task": t.ID, "seq": r.seq,
		"kind": r.kind, "snapshot": r.v["snapshot"], "summary": summary(r.v)}); err != nil {
		return nil, err
	}
	platform.Log("record.indexed", "task", t.ID, "seq", r.seq, "kind", r.kind)
	return map[string]any{"seq": r.seq, "kind": r.kind}, nil
}

func recordRequired() error {
	return platform.Errorf("record_required", `Send {"claim", "record"} with a pastor.work_record@1 record.`,
		"a check-in, completion or pause needs a work record")
}

func postRecordRoute(tx *store.Tx, c *access.Caller, id, claim string, raw json.RawMessage, result *string) (map[string]any, error) {
	if len(raw) == 0 || string(raw) == "null" {
		return nil, recordRequired()
	}
	var head struct{ Kind string }
	json.Unmarshal(raw, &head)
	if head.Kind == "late_work" {
		return lateWork(tx, c, id, claim, raw)
	}
	t, err := held(tx, c, id, claim)
	if err != nil {
		return nil, err
	}
	r, err := checkRecord(raw)
	if err != nil {
		return nil, err
	}
	if err := checkFields(t, c.Agent, r); err != nil {
		return nil, err
	}
	event, ok := recordMoves[r.kind]
	if !ok {
		return nil, platform.Errorf("not_built", "Send a checkin, paused, completed or late_work record.",
			"%s records come with the handoff watcher", r.kind)
	}
	posted, err := postRecord(tx, t, r, c.Agent)
	if err != nil {
		return nil, err
	}
	if t, err = Get(tx, id); err != nil {
		return nil, err
	}
	var after *Task
	switch event {
	case "CHECKIN":
		back := false
		for _, f := range HandBack {
			if back, err = f(tx, t); err != nil || back {
				break
			}
		}
		if err != nil {
			return nil, err
		}
		if back {
			after, err = stop(tx, t, "PAUSE", c.Agent, "handed_back", nil)
			break
		}
		now := platform.NowMS()
		after, err = Move(tx, t, event, c.Agent, map[string]any{"slice_ends_ms": now + sliceMS(), "lease_until_ms": now + leaseMS()})
	case "COMPLETE":
		text := r.note
		if result != nil && *result != "" {
			text = *result
		}
		after, err = Move(tx, t, event, c.Agent, map[string]any{"result": text})
	default:
		after, err = stop(tx, t, event, c.Agent, *r.reason, r.resetsAtMS)
	}
	if err != nil {
		return nil, err
	}
	return map[string]any{"task": after.View(), "record": posted}, nil
}

// lateWork posts a record of edits made under a claim the agent held before, without moving the task.
func lateWork(tx *store.Tx, c *access.Caller, id, claim string, raw json.RawMessage) (map[string]any, error) {
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	named := platform.SHA256(claim)
	before := t.ClaimHash != nil && *t.ClaimHash == named
	if !before {
		var one int
		err := tx.QueryRow(`SELECT 1 FROM work_records WHERE task = ? AND claim_hash = ? LIMIT 1`, id, named).Scan(&one)
		if err != nil && !errors.Is(err, sql.ErrNoRows) {
			return nil, err
		}
		before = err == nil
	}
	if !before || t.Holds(c.Agent, claim) {
		return nil, platform.Errorf("forbidden", "Post late work with the claim your agent held when it made those edits; a live controller checks in instead.",
			"late work on task %s names a claim %s held before", id, c.Agent)
	}
	r, err := checkRecord(raw)
	if err != nil {
		return nil, err
	}
	if err := checkFields(t, c.Agent, r); err != nil {
		return nil, err
	}
	posted, err := postRecord(tx, t, r, c.Agent)
	if err != nil {
		return nil, err
	}
	platform.Log("record.late_work", "task", id, "agent", c.Agent, "seq", r.seq)
	if t, err = Get(tx, id); err != nil {
		return nil, err
	}
	return map[string]any{"task": t.View(), "record": posted}, nil
}

// recordLanded answers a record sent again after the first one took effect, as the first answer did.
func recordLanded(tx *store.Tx, c *access.Caller, id, claim string, raw json.RawMessage) (map[string]any, error) {
	var sent struct {
		Kind string
		Seq  int64
	}
	if json.Unmarshal(raw, &sent) != nil || landed[sent.Kind] == nil {
		return nil, nil
	}
	t, err := Get(tx, id)
	if err != nil {
		return nil, err
	}
	var kind string
	err = tx.QueryRow(`SELECT kind FROM work_records WHERE task = ? AND seq = ? AND agent = ? AND claim_hash = ?`,
		id, sent.Seq, c.Agent, platform.SHA256(claim)).Scan(&kind)
	if errors.Is(err, sql.ErrNoRows) || (err == nil && (kind != sent.Kind || !landed[kind][t.State])) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	platform.Log("record.retry_landed", "task", id, "seq", sent.Seq, "agent", c.Agent)
	return map[string]any{"task": t.View(), "record": map[string]any{"seq": sent.Seq, "kind": kind}}, nil
}

func records(tx *store.Tx, id string) ([]json.RawMessage, error) {
	rows, err := tx.Query(`SELECT body FROM work_records WHERE task = ? ORDER BY seq`, id)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []json.RawMessage{}
	for rows.Next() {
		var body string
		if err := rows.Scan(&body); err != nil {
			return nil, err
		}
		out = append(out, json.RawMessage(body))
	}
	return out, rows.Err()
}

// hubRecord is the paused record the hub writes when it stops a task itself.
func hubRecord(t *Task, reason string) (*record, error) {
	saved := t.RecordSeq
	var snap any
	newest := " No snapshot was pushed."
	if t.SnapshotCommit != nil && t.SnapshotRef != nil {
		snap = map[string]any{"ref": *t.SnapshotRef, "commit": *t.SnapshotCommit, "taken_at_ms": t.SnapshotTakenMS}
		short := platform.Truncate(*t.SnapshotCommit, 12)
		newest = fmt.Sprintf(" The newest snapshot is %s on %s.", short, *t.SnapshotRef)
	}
	note := fmt.Sprintf("Paused by the hub: %s. No work record was saved before the pause.", reason)
	if saved > 0 {
		note = fmt.Sprintf("Paused by the hub: %s. The latest work record is %d.", reason, saved)
	}
	raw, err := platform.Marshal(struct {
		Task       string   `json:"task"`
		Repo       string   `json:"repo"`
		Seq        int64    `json:"seq"`
		Kind       string   `json:"kind"`
		Agent      string   `json:"agent"`
		Harness    any      `json:"harness"`
		AtMS       int64    `json:"at_ms"`
		Reason     string   `json:"reason"`
		ResetsAtMS any      `json:"resets_at_ms"`
		Base       any      `json:"base"`
		OnMain     []string `json:"on_main"`
		Snapshot   any      `json:"snapshot"`
		Files      []any    `json:"files"`
		Diff       string   `json:"diff"`
		DiffTrunc  bool     `json:"diff_truncated"`
		DiffSHA256 string   `json:"diff_sha256"`
		Withheld   []any    `json:"withheld"`
		Note       string   `json:"note"`
	}{t.ID, t.Space, saved + 1, "paused", access.Hub, nil, platform.NowMS(), reason, nil, nil, []string{}, snap, []any{}, "",
		false, platform.SHA256(""), []any{}, note + newest})
	if err != nil {
		return nil, err
	}
	return checkRecord(raw)
}
