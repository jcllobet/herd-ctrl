package tasks

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/hubtest"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

// Ports of test_flow_work_record's hub cases: what a record must be, where it is kept, and who reads it back.

func exactDiff(size int) string {
	head := "diff --git a/data.csv b/data.csv\n--- a/data.csv\n+++ b/data.csv\n@@ -0,0 +1 @@\n+"
	return head + strings.Repeat("x", size-len(head)-1) + "\n"
}

func files(count int) []any {
	var out []any
	for i := 0; i < count; i++ {
		out = append(out, M{"path": fmt.Sprintf("src/component_%03d/module.py", i), "change": "modified", "added": 3,
			"removed": 1, "region": nil, "binary": false})
	}
	return out
}

// size is the record's length as compact JSON, written as the reference writes it (no HTML escapes).
func size(v any) int {
	raw, _ := platform.Marshal(v)
	return len(raw)
}

func sized(task string, seq, want int) M {
	r := hubtest.Record(task, space, seq, jesus, "checkin", M{"files": files(200)})
	for _, f := range r["files"].([]any) {
		item := f.(M)
		path := item["path"].(string)
		item["path"] = path + strings.Repeat("x", min(1000-len(path), want-size(r)))
	}
	return r
}

func diffed(diff string) M { return M{"diff": diff, "diff_sha256": platform.SHA256(diff)} }

func TestACheckInOrCompletionWithoutARecordIsRefused(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	for _, body := range []M{{"claim": h.claim}, {"claim": h.claim, "result": "pushed a1b2c3"}, {"claim": h.claim, "record": nil}} {
		c.refused(409, "record_required", "/v1/tasks/"+h.task+"/records", body, c.Tokens[jesus])
	}
	task := c.task(h.task)
	hubtest.Eq(t, []any{task["state"], task["record_seq"]}, []any{"working", 0.0})
}

func TestARecordAtTheContractLimitsIsAcceptedAndOnePastThemIsRefused(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	accepted := []M{
		hubtest.Record(h.task, space, 1, jesus, "checkin", M{"files": files(200)}),
		sized(h.task, 2, 65536),
		hubtest.Record(h.task, space, 3, jesus, "checkin", diffed(exactDiff(32768))),
	}
	refused := []M{
		hubtest.Record(h.task, space, 4, jesus, "checkin", M{"files": files(201)}),
		sized(h.task, 4, 65537),
		hubtest.Record(h.task, space, 4, jesus, "checkin", diffed(exactDiff(32769))),
	}
	hubtest.Eq(t, []int{size(accepted[1]), size(refused[1])}, []int{65536, 65537})
	for _, r := range accepted {
		c.As(jesus).OK("/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": r})
	}
	for _, r := range refused {
		c.refused(400, "invalid_input", "/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": r}, c.Tokens[jesus])
	}
	var want []any
	raw, _ := json.Marshal(accepted)
	json.Unmarshal(raw, &want)
	hubtest.Eq(t, c.As(jan).OK("/v1/tasks/"+h.task+"/records", nil)["records"], want)
}

func TestARecordNamesItsOwnTaskRepositoryWriterAndNextSeq(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	other := c.newTask(jesus, "another task")["id"].(string)
	for field, r := range map[string]M{
		"task":  hubtest.Record(other, space, 1, jesus, "checkin", nil),
		"repo":  hubtest.Record(h.task, "github.com/x/y", 1, jesus, "checkin", nil),
		"agent": hubtest.Record(h.task, space, 1, jan, "checkin", nil),
		"seq":   hubtest.Record(h.task, space, 2, jesus, "checkin", nil),
	} {
		body := c.refused(400, "invalid_input", "/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": r}, c.Tokens[jesus])
		if !strings.Contains(body["message"].(string), "$.record."+field) {
			t.Errorf("%s: %v", field, body)
		}
	}
}

func TestACheckInIsKeptWholeAndAnotherAgentReadsItBack(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	mine := hubtest.Record(h.task, space, 1, jesus, "checkin", M{"snapshot": M{"ref": "refs/pastor/work/" + h.task,
		"commit": "4b7d2a91", "taken_at_ms": start}})
	posted := c.As(jesus).OK("/v1/tasks/"+h.task+"/records", M{"claim": h.claim, "record": mine})
	hubtest.Eq(t, posted["record"], M{"seq": 1.0, "kind": "checkin"})
	var want any
	raw, _ := json.Marshal(mine)
	json.Unmarshal(raw, &want)
	hubtest.Eq(t, c.As(jan).OK("/v1/tasks/"+h.task+"/records", nil)["records"], []any{want})
	hubtest.Eq(t, c.task(h.task)["snapshot_commit"], "4b7d2a91")
	ev := c.Events("record.posted")[0]
	sum := ev.Data["summary"].(M)
	hubtest.Eq(t, []any{ev.Thread, sum["seq"], sum["files_total"], sum["added"], sum["diff_sha256"], sum["attachment"]},
		[]any{h.task, 1.0, 1.0, 1.0, platform.SHA256(hubtest.Diff), "work_record-1.json"})
	for _, m := range c.As(jan).OK("/v1/threads/show", M{"thread": h.task})["messages"].([]any) {
		if strings.Contains(m.(M)["text"].(string), "refund rejects bad amounts") {
			t.Fatalf("a record is no message in the thread: %v", m)
		}
	}
}

func TestCompletionTakesACompletedRecordAndAnswersTheSameWhenSentAgain(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	body := M{"claim": h.claim, "record": hubtest.Record(h.task, space, 1, jesus, "completed", nil), "result": "pushed a1b2c3"}
	done := c.As(jesus).OK("/v1/tasks/"+h.task+"/records", body)
	hubtest.Eq(t, []any{done["task"].(M)["state"], done["task"].(M)["result"]}, []any{"completed", "pushed a1b2c3"})
	hubtest.Eq(t, c.As(jesus).OK("/v1/tasks/"+h.task+"/records", body), done)
	paused := c.claimed(jesus)
	pause := c.record(paused, 1, jesus, "paused", nil)
	first := c.As(jesus).OK("/v1/tasks/"+paused.task+"/records", pause)
	hubtest.Eq(t, c.As(jesus).OK("/v1/tasks/"+paused.task+"/records", pause), first)
	c.refused(409, "claim_lost", "/v1/tasks/"+paused.task+"/records", c.record(paused, 2, jesus, "paused", nil), c.Tokens[jesus])
	noted := c.claimed(jesus)
	finished := c.As(jesus).OK("/v1/tasks/"+noted.task+"/records", c.record(noted, 1, jesus, "completed", M{"note": "all done"}))
	hubtest.Eq(t, finished["task"].(M)["result"], "all done")
}

func TestAHandoffRecordWaitsForTheWatcher(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.refused(501, "not_built", "/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "handoff", nil), c.Tokens[jesus])
}

func TestEditsAfterTheTaskMovedOnArePostedAsLateWork(t *testing.T) {
	c := newTaskCase(t)
	h := c.claimed(jesus)
	c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 1, jesus, "checkin", nil))
	c.refused(403, "forbidden", "/v1/tasks/"+h.task+"/records", c.record(h, 2, jesus, "late_work", nil), c.Tokens[jesus])
	c.OK("/v1/tasks/"+h.task+"/cancel", M{"reason": "elsewhere"}, c.Owner["jesus"])
	late := c.As(jesus).OK("/v1/tasks/"+h.task+"/records", c.record(h, 2, jesus, "late_work", M{"snapshot": nil}))
	hubtest.Eq(t, []any{late["task"].(M)["state"], late["record"]}, []any{"canceled", M{"seq": 2.0, "kind": "late_work"}})
	c.refused(403, "forbidden", "/v1/tasks/"+h.task+"/records", M{"claim": "tc_never", "record": hubtest.Record(h.task, space, 3, jesus, "late_work", nil)}, c.Tokens[jesus])
	var kinds []any
	for _, r := range c.records(h.task) {
		kinds = append(kinds, r.(M)["kind"])
	}
	hubtest.Eq(t, kinds, []any{"checkin", "late_work"})
}

func recordOf(task string, extra M) []byte {
	raw, _ := json.Marshal(hubtest.Record(task, space, 1, jesus, "checkin", extra))
	return raw
}

func TestADiffThatDoesNotMatchItsHashIsRefused(t *testing.T) {
	_, err := checkRecord(recordOf("t_1", M{"diff_sha256": platform.SHA256("other")}))
	if err == nil || !strings.HasPrefix(err.(*platform.Error).Message, "$.diff_sha256") {
		t.Fatal(err)
	}
	if _, err := checkRecord(recordOf("t_1", M{"diff_sha256": platform.SHA256("other"), "diff_truncated": true})); err != nil {
		t.Fatal(err)
	}
	if _, err := checkRecord(recordOf("t_1", M{"kind": "paused"})); err == nil || !strings.Contains(err.Error(), "$.reason") {
		t.Fatal(err)
	}
}

func TestAPathOutsideTheRepositoryIsRefused(t *testing.T) {
	for _, path := range []string{"../secrets.txt", "src/../../etc/passwd", "..\\secrets.txt", "/etc/passwd", "C:\\Users\\jan\\.ssh\\id_rsa", "~/x"} {
		_, err := checkRecord(recordOf("t_1", M{"withheld": []any{M{"path": path, "why": "secret"}}}))
		if err == nil || !strings.HasPrefix(err.(*platform.Error).Message, "$.withheld[0].path") {
			t.Errorf("%s: %v", path, err)
		}
	}
	_, err := checkRecord(recordOf("t_1", M{"intents": []any{M{"file": "../x.py", "region": "*"}}}))
	if err == nil || !strings.HasPrefix(err.(*platform.Error).Message, "$.intents[0].file") {
		t.Fatal(err)
	}
}

func TestARecordIsMeasuredAsTheReferenceWritesIt(t *testing.T) {
	for text, want := range map[string]int{`{"a":"é\n\u0001\"","b":[1,2.5,true,null],"c":{}}`: 49, `[]`: 2, `{"x":[]}`: 8} {
		decoded, err := contract.Decode([]byte(text))
		if err != nil {
			t.Fatal(err)
		}
		hubtest.Eq(t, compactSize(decoded), want)
	}
}
