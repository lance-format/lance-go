package main

import (
	"crypto/sha256"
	"crypto/sha512"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestAcquireRejectsUnverifiedZstdArchive(t *testing.T) {
	const asset = "lance-c-v0.2.0-beta.1-x86_64-unknown-linux-gnu.tar.zst"
	const releasePath = "/releases/download/v0.2.0-beta.1/"
	// An invalid stream distinguishes a checksum error from an attempt to decode.
	payload := "invalid compressed archive"
	digest256 := fmt.Sprintf("%x", sha256.Sum256([]byte(payload)))
	digest512 := fmt.Sprintf("%x", sha512.Sum512([]byte(payload)))
	sidecar256 := digest256 + "  " + asset + "\n"
	sidecar512 := digest512 + "  " + asset + "\n"
	otherAsset := "lance-c-v0.2.0-beta.1-aarch64-unknown-linux-gnu.tar.zst"

	pinned := testPin(t)
	pinned.archiveFormat = tarZstd
	spec, err := resolveTarget("linux/amd64")
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		name   string
		omit   string
		sha256 string
		sha512 string
		want   string
	}{
		{name: "unpublished archive", omit: asset, want: "must publish the linux/amd64 archive " + asset},
		{name: "missing sha256", omit: asset + ".sha256", want: "must provide " + asset + ".sha256"},
		{name: "missing sha512", omit: asset + ".sha512", want: "must provide " + asset + ".sha512"},
		{name: "sha256 names XZ", sha256: digest256 + "  " + strings.TrimSuffix(asset, ".zst") + ".xz\n", want: "do not belong together"},
		{name: "sha512 names another target", sha512: digest512 + "  " + otherAsset + "\n", want: "do not belong together"},
		{name: "malformed sha512", sha512: sidecar256, want: "lowercase SHA-512"},
		{name: "sha256 differs", sha256: strings.Repeat("a", 64) + "  " + asset + "\n", want: "archive SHA-256 is"},
		{name: "sha512 differs", sha512: strings.Repeat("b", 128) + "  " + asset + "\n", want: "archive SHA-512 is"},
	} {
		t.Run(test.name, func(t *testing.T) {
			files := map[string]string{asset: payload, asset + ".sha256": sidecar256, asset + ".sha512": sidecar512}
			if test.sha256 != "" {
				files[asset+".sha256"] = test.sha256
			}
			if test.sha512 != "" {
				files[asset+".sha512"] = test.sha512
			}
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				name, _ := strings.CutPrefix(r.URL.Path, releasePath)
				content, ok := files[name]
				if !ok {
					t.Errorf("unexpected release asset request %s", r.URL.Path)
				}
				if !ok || name == test.omit {
					http.NotFound(w, r)
					return
				}
				_, _ = io.WriteString(w, content)
			}))
			defer server.Close()

			selected := pinned
			selected.repo = server.URL
			out := t.TempDir()
			err := acquire(selected, spec, out, "", headerExpectation{}, acquisitionOptions{})
			if err == nil || !strings.Contains(err.Error(), test.want) {
				t.Fatalf("acquire = %v, want %q", err, test.want)
			}
			for _, name := range []string{"include", "lib", recordName} {
				if _, err := os.Stat(filepath.Join(out, name)); !errors.Is(err, os.ErrNotExist) {
					t.Errorf("unexpected output %s: %v", name, err)
				}
			}
		})
	}
}

// TestAcquireFullSDKFixtures runs the normal acquisition code against local
// release assets over loopback. The fixture directory contains assets/, a pin
// per format (tar.xz.go and tar.zst.go), and expected.json keyed by target and
// format with independently verified acquisition record values.
func TestAcquireFullSDKFixtures(t *testing.T) {
	dir := os.Getenv("LANCE_C_RELEASE_FIXTURES")
	if dir == "" {
		t.Skip("set LANCE_C_RELEASE_FIXTURES to a local full SDK fixture directory")
	}
	data, err := os.ReadFile(filepath.Join(dir, "expected.json"))
	if err != nil {
		t.Fatal(err)
	}
	var expected map[string]map[archiveFormat]map[string]string
	if err := json.Unmarshal(data, &expected); err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	writeSDKRoot(t, root, nil)

	for _, format := range []archiveFormat{tarZstd, tarXZ} {
		t.Run(string(format), func(t *testing.T) {
			pinned, err := readPin(filepath.Join(dir, string(format)+".go"))
			if err != nil {
				t.Fatal(err)
			}
			if pinned.archiveFormat != format {
				t.Fatalf("pin selects %q, want %q", pinned.archiveFormat, format)
			}
			assets := http.FileServer(http.Dir(filepath.Join(dir, "assets")))
			server := httptest.NewServer(http.StripPrefix("/releases/download/"+pinned.release+"/", assets))
			defer server.Close()
			pinned.repo = server.URL
			for _, spec := range targets {
				t.Run(spec.triple, func(t *testing.T) {
					want := expected[spec.name][format]
					if len(want) == 0 {
						t.Fatal("fixture has no expected identities for this target and format")
					}
					out := t.TempDir()
					if err := acquire(pinned, spec, out, root, headerExpectation{identity: pinned.headerIdentitySHA}, acquisitionOptions{}); err != nil {
						t.Fatal(err)
					}
					record, err := readRecord(filepath.Join(out, recordName))
					if err != nil {
						t.Fatal(err)
					}
					values := make(map[string]string)
					for _, line := range strings.Split(record, "\n") {
						if key, value, ok := strings.Cut(line, "="); ok {
							values[key] = value
						}
					}
					for key, value := range want {
						if values[key] != value {
							t.Errorf("%s = %q, want %q", key, values[key], value)
						}
					}
					if values["fetch_lance_c_release"] != "ok" {
						t.Error("acquisition record has no success marker")
					}
					libraries, err := os.ReadDir(filepath.Join(out, "lib"))
					if err != nil {
						t.Fatal(err)
					}
					wantLibraryCount := 1
					if spec.importLibraryMember != "" {
						wantLibraryCount++
					}
					if len(libraries) != wantLibraryCount {
						t.Errorf("extracted %d library members, want %d", len(libraries), wantLibraryCount)
					}
					t.Logf("verified acquisition record:\n%s", record)
				})
			}
		})
	}
}
