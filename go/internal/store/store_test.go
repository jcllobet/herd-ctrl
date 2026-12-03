package store

import (
	"errors"
	"path/filepath"
	"testing"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
)

func TestOpenAppliesSchemaOnceAndTranslatesConstraintErrors(t *testing.T) {
	path := filepath.Join(t.TempDir(), "hub.db")
	db, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	db.Close()
	db, err = Open(path) // second open applies nothing new
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	ran := false
	err = db.Write(func(tx *Tx) error {
		tx.AfterCommit(func() { ran = true })
		_, err := tx.Exec(`INSERT INTO members(login, state, updated_ms) VALUES ('jan', 'member', 1)`) // since_ms missing
		return err
	})
	var pe *platform.Error
	if !errors.As(err, &pe) || pe.Code != "invalid_state" {
		t.Fatalf("want invalid_state, got %v", err)
	}
	if ran {
		t.Fatal("after-commit ran for a rolled back transaction")
	}
	if err := db.Read(func(tx *Tx) error {
		_, err := tx.Exec(`INSERT INTO hub_secret(id, secret) VALUES (1, 'x')`)
		return err
	}); err == nil {
		t.Fatal("a read transaction wrote")
	}
}
