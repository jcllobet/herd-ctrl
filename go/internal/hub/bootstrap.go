package hub

import (
	"encoding/json"
	"os"
	"path/filepath"

	"github.com/jcllobet/pastor-ai/go/internal/access"
	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/internal/store"
)

type OwnerTokens struct {
	Owner    string `json:"owner"`
	Frontend string `json:"frontend"`
}

// BootstrapOwners gives each owner an owner token and a frontend token, makes them founding members, and
// writes the tokens to path (mode 0600), keeping tokens already in the file.
func BootstrapOwners(db *store.DB, path string, owners []string) (map[string]OwnerTokens, error) {
	kept := map[string]OwnerTokens{}
	if raw, err := os.ReadFile(path); err == nil {
		if err := json.Unmarshal(raw, &kept); err != nil {
			return nil, platform.Errorf("invalid_input", "Delete it to issue new tokens, or point --bootstrap-owner-tokens elsewhere.",
				"%s is not a tokens file: %v", path, err)
		}
	}
	tokens := map[string]OwnerTokens{}
	err := db.Write(func(tx *store.Tx) error {
		for _, owner := range owners {
			if !platform.ValidOwner(owner) {
				return platform.Errorf("invalid_input", "Owners are GitHub logins: lowercase letters, digits, - or _.", "%q is not an owner name", owner)
			}
			mine := kept[owner]
			ot, _, err := access.Register(tx, map[string]any{"agent": owner, "owner": owner, "kind": "human", "name": owner}, "owner", mine.Owner)
			if err != nil {
				return err
			}
			ft, _, err := access.Register(tx, map[string]any{"agent": owner + "/frontend", "owner": owner, "kind": "human",
				"name": owner + "'s frontend"}, "frontend", mine.Frontend)
			if err != nil {
				return err
			}
			tokens[owner] = OwnerTokens{ot, ft}
			if err := access.Found(tx, owner); err != nil {
				return err
			}
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	raw, _ := json.MarshalIndent(tokens, "", " ")
	tmp := filepath.Join(filepath.Dir(path), "."+filepath.Base(path)+".tmp")
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return nil, err
	}
	return tokens, os.Rename(tmp, path)
}
