// Package store is the hub's SQLite database: one writer connection, a pool of readers, WAL.
//
// The schema is the files in schema/, applied once each in name order. Each component owns its own files
// (0001_core.sql, 0100_registry.sql, ...), so components grow their tables without touching each other's.
package store

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"embed"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	sqlite "modernc.org/sqlite"
)

//go:embed schema/*.sql
var schemaFS embed.FS

type DB struct {
	Path    string
	writer  *sql.DB
	reader  *sql.DB
	Changed Signal // published after each commit that appended events
}

// Signal wakes everyone waiting on it. Wait returns a channel closed at the next Publish.
type Signal struct {
	mu sync.Mutex
	ch chan struct{}
}

func (s *Signal) Wait() <-chan struct{} {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ch == nil {
		s.ch = make(chan struct{})
	}
	return s.ch
}

func (s *Signal) Publish() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ch != nil {
		close(s.ch)
		s.ch = nil
	}
}

// Tx is one transaction. Callbacks added with AfterCommit run once it commits.
type Tx struct {
	*sql.Tx
	DB       *DB
	ReadOnly bool
	after    []func()
	memo     map[string]any
}

func (tx *Tx) AfterCommit(f func()) { tx.after = append(tx.after, f) }

// Memo reads a value once per transaction: later calls with the same key answer the first read.
func (tx *Tx) Memo(key string, read func() (any, error)) (any, error) {
	if v, ok := tx.memo[key]; ok {
		return v, nil
	}
	v, err := read()
	if err == nil {
		if tx.memo == nil {
			tx.memo = map[string]any{}
		}
		tx.memo[key] = v
	}
	return v, err
}

// Scanner is one row to scan: a *sql.Row, or *sql.Rows on a row.
type Scanner interface{ Scan(dest ...any) error }

// Rows runs a query and scans every row it returns with scan.
func Rows[T any](tx *Tx, scan func(Scanner) (T, error), query string, args ...any) ([]T, error) {
	rows, err := tx.Query(query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []T
	for rows.Next() {
		v, err := scan(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, rows.Err()
}

// Update sets columns of the rows where matches, in sorted column order. End where with RETURNING to read
// the changed row back; a row that no longer matches scans as sql.ErrNoRows.
func (tx *Tx) Update(table string, set map[string]any, where string, args ...any) *sql.Row {
	cols := slices.Sorted(maps.Keys(set))
	vals := make([]any, 0, len(cols)+len(args))
	for i, c := range cols {
		vals = append(vals, set[c])
		cols[i] = c + " = ?"
	}
	return tx.QueryRow(`UPDATE `+table+` SET `+strings.Join(cols, ", ")+` WHERE `+where, append(vals, args...)...)
}

// Strings reads the one column a query returns.
func (tx *Tx) Strings(query string, args ...any) ([]string, error) {
	rows, err := tx.Query(query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var s string
		if err := rows.Scan(&s); err != nil {
			return nil, err
		}
		out = append(out, s)
	}
	return out, rows.Err()
}

// Nullable is a scanned nullable column as JSON shows it: its value, or nil.
func Nullable(v driver.Valuer) any {
	out, _ := v.Value()
	return out
}

// NullIfEmpty stores "" as NULL.
func NullIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func Placeholders(n int) string { return strings.TrimSuffix(strings.Repeat("?, ", n), ", ") }

func dsn(path string, readonly bool) string {
	q := "_pragma=busy_timeout(15000)&_pragma=foreign_keys(1)&_pragma=synchronous(NORMAL)&_pragma=journal_mode(WAL)"
	if readonly {
		q += "&_pragma=query_only(1)"
	} else {
		q += "&_txlock=immediate"
	}
	return "file:" + path + "?" + q
}

// Open opens or creates the database at path and applies every schema file it has not applied yet.
func Open(path string) (*DB, error) {
	if path == "" || path == ":memory:" {
		return nil, platform.Errorf("invalid_input", "Pass --db PATH or set PASTOR_DB.", "the hub needs a SQLite file path")
	}
	abs, _ := filepath.Abs(path)
	if err := os.MkdirAll(filepath.Dir(abs), 0o700); err != nil {
		return nil, platform.Errorf("database_error", "Pass --db with a path in a folder this user can write.",
			"cannot create the folder of %s: %v", abs, err)
	}
	w, err := sql.Open("sqlite", dsn(abs, false))
	if err != nil {
		return nil, err
	}
	w.SetMaxOpenConns(1)
	w.SetMaxIdleConns(1)
	w.SetConnMaxLifetime(0)
	db := &DB{Path: abs, writer: w}
	if err := db.migrate(); err != nil {
		w.Close()
		return nil, err
	}
	r, err := sql.Open("sqlite", dsn(abs, true))
	if err != nil {
		w.Close()
		return nil, err
	}
	r.SetMaxOpenConns(16)
	r.SetMaxIdleConns(16)
	db.reader = r
	return db, nil
}

func (db *DB) Close() error {
	if db.reader != nil {
		db.reader.Close()
	}
	return db.writer.Close()
}

func (db *DB) migrate() error {
	entries, err := schemaFS.ReadDir("schema")
	if err != nil {
		return err
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	sort.Strings(names)
	return db.Write(func(tx *Tx) error {
		if _, err := tx.Exec(`CREATE TABLE IF NOT EXISTS schema_files (name TEXT PRIMARY KEY, applied_ms INTEGER NOT NULL)`); err != nil {
			return err
		}
		for _, name := range names {
			var one int
			if tx.QueryRow(`SELECT 1 FROM schema_files WHERE name = ?`, name).Scan(&one) == nil {
				continue
			}
			body, _ := schemaFS.ReadFile("schema/" + name)
			if _, err := tx.Exec(string(body)); err != nil {
				return fmt.Errorf("schema %s: %w", name, err)
			}
			if _, err := tx.Exec(`INSERT INTO schema_files(name, applied_ms) VALUES (?, ?)`, name, platform.NowMS()); err != nil {
				return err
			}
		}
		return nil
	})
}

func (db *DB) Write(fn func(*Tx) error) error { return db.run(db.writer, false, fn) }

func (db *DB) Read(fn func(*Tx) error) error { return db.run(db.reader, true, fn) }

func (db *DB) run(pool *sql.DB, readonly bool, fn func(*Tx) error) (err error) {
	sqlTx, err := pool.BeginTx(context.Background(), &sql.TxOptions{ReadOnly: readonly})
	if err != nil {
		return translate(err)
	}
	tx := &Tx{Tx: sqlTx, DB: db, ReadOnly: readonly}
	defer func() {
		if p := recover(); p != nil {
			sqlTx.Rollback()
			panic(p)
		}
	}()
	if err := fn(tx); err != nil {
		sqlTx.Rollback()
		return translate(err)
	}
	if err := sqlTx.Commit(); err != nil {
		return translate(err)
	}
	for _, f := range tx.after {
		f()
	}
	return nil
}

func translate(err error) error {
	var pe *platform.Error
	if errors.As(err, &pe) {
		return pe
	}
	var se *sqlite.Error
	if errors.As(err, &se) {
		if se.Code()&0xff == 19 { // SQLITE_CONSTRAINT
			return platform.Errorf("invalid_state", "Read the current state and retry with a change the rules allow.",
				"the change breaks a store rule: %s", strings.TrimSpace(se.Error()))
		}
		return platform.Errorf("database_error", "Retry shortly; the hub database is busy.", "database error: %v", se)
	}
	return err
}
