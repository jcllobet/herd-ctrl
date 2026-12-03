// Package contract checks values against the wire schemas in spec/schemas.
//
// It implements the same subset of JSON Schema as the reference (type, enum, required, properties,
// additionalProperties, items, minItems, maxItems, minLength, maxLength, minimum) and reports the
// first bad field by path, such as $.to[0].kind.
package contract

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"sync"
	"unicode/utf8"

	"github.com/jcllobet/pastor-ai/go/internal/platform"
	"github.com/jcllobet/pastor-ai/go/spec"
)

const safeInteger = 1<<53 - 1

var keywords = map[string]bool{"$schema": true, "$id": true, "title": true, "description": true, "type": true,
	"enum": true, "required": true, "properties": true, "additionalProperties": true, "items": true,
	"minItems": true, "maxItems": true, "minLength": true, "maxLength": true, "minimum": true}

type Schema map[string]any

var (
	once    sync.Once
	schemas map[string]Schema
	loadErr error
)

// Schemas returns every schema by name ("envelope@1"), loading spec/schemas once.
func Schemas() map[string]Schema {
	once.Do(func() {
		schemas = map[string]Schema{}
		entries, err := spec.FS.ReadDir("schemas")
		if err != nil {
			loadErr = err
			return
		}
		for _, e := range entries {
			name := strings.TrimSuffix(e.Name(), ".schema.json")
			raw, _ := spec.FS.ReadFile("schemas/" + e.Name())
			var s Schema
			if err := json.Unmarshal(raw, &s); err != nil {
				loadErr = fmt.Errorf("%s: %w", e.Name(), err)
				return
			}
			if s["$id"] != name {
				loadErr = fmt.Errorf("%s: $id must be %q", e.Name(), name)
				return
			}
			if err := checkKeywords(s, name); err != nil {
				loadErr = err
				return
			}
			schemas[name] = s
		}
	})
	if loadErr != nil {
		panic(loadErr)
	}
	return schemas
}

func checkKeywords(s Schema, where string) error {
	for k := range s {
		if !keywords[k] {
			return fmt.Errorf("%s uses %q, which contract does not implement", where, k)
		}
	}
	if props, ok := s["properties"].(map[string]any); ok {
		for name, sub := range props {
			if err := checkKeywords(sub.(map[string]any), where+"."+name); err != nil {
				return err
			}
		}
	}
	if items, ok := s["items"].(map[string]any); ok {
		return checkKeywords(items, where+"[]")
	}
	return nil
}

// Decode reads JSON keeping numbers exact, so 1 and 1.0 stay apart as they do on the wire.
func Decode(raw []byte) (any, error) {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	var v any
	if err := d.Decode(&v); err != nil {
		return nil, err
	}
	if d.More() {
		return nil, fmt.Errorf("more than one JSON value")
	}
	return v, nil
}

// Int reads a whole number from a value Decode (json.Number) or json.Unmarshal (float64) produced.
func Int(v any) int64 {
	switch n := v.(type) {
	case json.Number:
		i, _ := n.Int64()
		return i
	case float64:
		return int64(n)
	}
	return 0
}

// CheckValue validates a Go value, such as a map a component built, against schema name: it goes through JSON
// so the value is checked exactly as the wire form of it would be.
func CheckValue(name string, value any) error {
	_, err := Decoded(name, value)
	return err
}

// Decoded is CheckValue with the checked value back in the form Decode gives, with whole numbers as
// json.Number, which is what a route reads with Int.
func Decoded(name string, value any) (any, error) {
	raw, err := json.Marshal(value)
	if err != nil {
		return nil, err
	}
	decoded, err := Decode(raw)
	if err != nil {
		return nil, err
	}
	if err := Check(name, decoded); err != nil {
		return nil, err
	}
	return decoded, nil
}

// Check validates value (as from Decode) against schema name.
func Check(name string, value any) error {
	s, ok := Schemas()[name]
	if !ok {
		return fmt.Errorf("no schema %s", name)
	}
	if path, problem := validate(s, value, "$"); path != "" {
		return platform.Errorf("invalid_input", fmt.Sprintf("Send a body that matches %s, in spec/schemas/%s.schema.json.", name, name),
			"%s: %s", path, problem)
	}
	return nil
}

// Parse decodes raw JSON, validates it against schema name and unmarshals it into out.
func Parse(name string, raw []byte, out any) error {
	v, err := Decode(raw)
	if err != nil {
		return platform.Errorf("invalid_input", "Send one JSON object encoded as UTF-8.", "the body is not JSON: %v", err)
	}
	if err := Check(name, v); err != nil {
		return err
	}
	if out != nil {
		if err := json.Unmarshal(raw, out); err != nil {
			return platform.Errorf("invalid_input", "Send a body that matches "+name+".", "%v", err)
		}
	}
	return nil
}

func typeNames(s Schema) []string {
	switch t := s["type"].(type) {
	case string:
		return []string{t}
	case []any:
		out := make([]string, len(t))
		for i, v := range t {
			out[i] = v.(string)
		}
		return out
	}
	return nil
}

func isType(name string, v any) bool {
	switch name {
	case "object":
		_, ok := v.(map[string]any)
		return ok
	case "array":
		_, ok := v.([]any)
		return ok
	case "string":
		_, ok := v.(string)
		return ok
	case "integer":
		n, ok := v.(json.Number)
		return ok && !strings.ContainsAny(string(n), ".eE")
	case "number":
		_, ok := v.(json.Number)
		return ok
	case "boolean":
		_, ok := v.(bool)
		return ok
	case "null":
		return v == nil
	}
	return false
}

func num(v any) float64 {
	switch n := v.(type) {
	case json.Number:
		f, _ := n.Float64()
		return f
	case float64:
		return n
	case int:
		return float64(n)
	}
	return 0
}

func equal(a, b any) bool {
	if n, ok := a.(json.Number); ok {
		if _, isNum := b.(float64); isNum {
			return num(n) == b.(float64)
		}
	}
	return fmt.Sprint(a) == fmt.Sprint(b) && fmt.Sprintf("%T", normalize(a)) == fmt.Sprintf("%T", normalize(b))
}

func normalize(v any) any {
	if n, ok := v.(json.Number); ok {
		return num(n)
	}
	return v
}

func validate(s Schema, v any, path string) (string, string) {
	if names := typeNames(s); len(names) > 0 {
		ok := false
		for _, n := range names {
			ok = ok || isType(n, v)
		}
		if !ok {
			return path, "must be " + strings.Join(names, " or ")
		}
	}
	if enum, ok := s["enum"].([]any); ok {
		found := false
		for _, e := range enum {
			found = found || equal(v, e)
		}
		if !found {
			parts := make([]string, len(enum))
			for i, e := range enum {
				b, _ := json.Marshal(e)
				parts[i] = string(b)
			}
			return path, "must be one of " + strings.Join(parts, ", ")
		}
	}
	switch x := v.(type) {
	case string:
		n := utf8.RuneCountInString(x)
		if m, ok := s["minLength"]; ok && n < int(num(m)) {
			return path, fmt.Sprintf("must have at least %v characters", m)
		}
		if m, ok := s["maxLength"]; ok && n > int(num(m)) {
			return path, fmt.Sprintf("must have at most %v characters", m)
		}
	case json.Number:
		f := num(x)
		if math.IsInf(f, 0) || math.IsNaN(f) || math.Abs(f) > safeInteger {
			return path, fmt.Sprintf("must be a finite number between -%d and %d", int64(safeInteger), int64(safeInteger))
		}
		if m, ok := s["minimum"]; ok && f < num(m) {
			return path, fmt.Sprintf("must be at least %v", m)
		}
	case []any:
		if m, ok := s["minItems"]; ok && len(x) < int(num(m)) {
			return path, fmt.Sprintf("must have at least %v items", m)
		}
		if m, ok := s["maxItems"]; ok && len(x) > int(num(m)) {
			return path, fmt.Sprintf("must have at most %v items", m)
		}
		if items, ok := s["items"].(map[string]any); ok {
			for i, item := range x {
				if p, prob := validate(items, item, fmt.Sprintf("%s[%d]", path, i)); p != "" {
					return p, prob
				}
			}
		}
	case map[string]any:
		props, _ := s["properties"].(map[string]any)
		if req, ok := s["required"].([]any); ok {
			for _, r := range req {
				if _, has := x[r.(string)]; !has {
					return path + "." + r.(string), "is required"
				}
			}
		}
		if ap, ok := s["additionalProperties"].(bool); ok && !ap {
			keys := make([]string, 0, len(x))
			for k := range x {
				keys = append(keys, k)
			}
			sort.Strings(keys)
			for _, k := range keys {
				if _, known := props[k]; !known {
					return path + "." + k, "is not allowed"
				}
			}
		}
		names := make([]string, 0, len(props))
		for k := range props {
			names = append(names, k)
		}
		sort.Strings(names)
		for _, k := range names {
			if val, has := x[k]; has {
				if p, prob := validate(props[k].(map[string]any), val, path+"."+k); p != "" {
					return p, prob
				}
			}
		}
	}
	return "", ""
}
