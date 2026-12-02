package daemon

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/jcllobet/pastor-ai/go/internal/contract"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

const (
	inlineDiffBytes = 32 * 1024
	recordLimit     = 64 * 1024
	maxFiles        = 200
	noteLimit       = 4000
)

var (
	fileStart = regexp.MustCompile(`(?m)^diff --git `)
	hunkStart = regexp.MustCompile(`(?m)^@@ `)
)

type recordFields struct {
	Task, Repo, Kind, Agent, Harness, Note, Reason string
	Seq                                            int64
	Snap                                           *Snap
	ResetsAtMS                                     *int64
}

// recordBytes is the size of a record as compact JSON, as the hub counts it.
func recordBytes(record M) int {
	raw, _ := platform.Marshal(record)
	return len(raw)
}

// splitBefore cuts text before every match of re, as Python's re.split with a lookahead does.
func splitBefore(re *regexp.Regexp, text string) []string {
	var parts []string
	at := 0
	for _, loc := range re.FindAllStringIndex(text, -1) {
		if loc[0] > at {
			parts = append(parts, text[at:loc[0]])
			at = loc[0]
		}
	}
	return append(parts, text[at:])
}

// firstHunks keeps the first hunk of each file of a diff, cut at a line within budget bytes.
func firstHunks(diff string, budget int) string {
	var kept strings.Builder
	for _, section := range splitBefore(fileStart, diff) {
		hunks := splitBefore(hunkStart, section)
		kept.WriteString(strings.Join(hunks[:min(2, len(hunks))], ""))
	}
	text := kept.String()
	if len(text) <= budget {
		return text
	}
	cut := text[:budget]
	cut = cut[:strings.LastIndexByte(cut, '\n')+1]
	return strings.ToValidUTF8(cut, "")
}

func nullString(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// workRecord builds a work_record@1 from a snapshot, cut to the record's limits.
func workRecord(saved *Saved, f recordFields) (M, error) {
	note := f.Note
	if saved.Failed != "" {
		why := fmt.Sprintf("\nPastor could not take a new snapshot (%s); the files and diff are from the last snapshot that reached the origin.",
			trim(saved.Failed, 200))
		note = platform.Truncate(note, noteLimit-len([]rune(why))) + why
	}
	var snap any
	if f.Snap != nil {
		snap = M{"ref": f.Snap.Ref, "commit": f.Snap.Commit, "taken_at_ms": f.Snap.TakenAtMS}
	}
	files := make([]any, 0, len(saved.Files))
	for _, file := range saved.Files[:min(len(saved.Files), maxFiles)] {
		files = append(files, file)
	}
	withheld := make([]any, 0, len(saved.Withheld))
	for _, w := range saved.Withheld[:min(len(saved.Withheld), maxFiles)] {
		withheld = append(withheld, M{"path": w.Path, "why": w.Why})
	}
	onMain := make([]any, 0, len(saved.OnMain))
	for _, c := range saved.OnMain[:min(len(saved.OnMain), maxFiles)] {
		onMain = append(onMain, c)
	}
	var resets any
	if f.ResetsAtMS != nil {
		resets = *f.ResetsAtMS
	}
	record := M{"task": f.Task, "repo": f.Repo, "seq": f.Seq, "kind": f.Kind, "agent": f.Agent,
		"harness": nullString(f.Harness), "at_ms": platform.NowMS(), "reason": nullString(f.Reason), "resets_at_ms": resets,
		"base": nullString(saved.Base), "on_main": onMain, "snapshot": snap, "files": files, "diff": saved.Diff,
		"diff_truncated": false, "diff_sha256": platform.SHA256(saved.Diff), "withheld": withheld, "note": platform.Truncate(note, noteLimit)}
	budget := inlineDiffBytes
	for len(str(record["diff"])) > inlineDiffBytes || recordBytes(record) > recordLimit {
		record["diff"], record["diff_truncated"] = firstHunks(saved.Diff, max(budget, 0)), true
		budget -= max(recordBytes(record)-recordLimit, 0) + 64
		if budget < 0 {
			break
		}
	}
	for recordBytes(record) > recordLimit && (len(list(record["withheld"])) > 0 || len(list(record["files"])) > 0) {
		longer := "files"
		if len(list(record["withheld"])) >= len(list(record["files"])) {
			longer = "withheld"
		}
		l := list(record[longer])
		record[longer] = l[:len(l)-1]
	}
	return record, checkRecord(record)
}

// checkRecord checks a record against work_record@1 before it leaves the laptop.
func checkRecord(record M) error {
	if err := contract.CheckValue("work_record@1", record); err != nil {
		return err
	}
	for _, key := range []string{"files", "withheld"} {
		for i, item := range list(record[key]) {
			if p := str(obj(item)["path"]); outside(p) {
				return platform.Errorf("invalid_input", "Name each file relative to the repository root, with no '..' and no leading '/'.",
					"$.%s[%d].path: '%s' is outside the repository", key, i, p)
			}
		}
	}
	platform.Log("record.built", "task", record["task"], "seq", record["seq"], "kind", record["kind"])
	return nil
}
