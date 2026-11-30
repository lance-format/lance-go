//go:build !lance_external_lib && (amd64 || arm64)

package lance_test

import (
	"os"
	"path/filepath"
	"testing"

	lance "github.com/lance-format/lance-go"
	"golang.org/x/sys/windows"
)

func TestWindowsLoadedLibraryPath(t *testing.T) {
	requireNative(t)
	library := lance.RuntimeInfo().Library
	wantSource := lance.RuntimeSourceBundle
	if os.Getenv("LANCE_LIB_PATH") != "" {
		wantSource = lance.RuntimeSourceLibPath
	}
	if library.Source != wantSource {
		t.Fatalf("Windows library source is %v, want %v", library.Source, wantSource)
	}
	name, err := windows.UTF16PtrFromString(filepath.Base(library.Path))
	if err != nil {
		t.Fatalf("encode loaded DLL name: %v", err)
	}
	var handle windows.Handle
	if err := windows.GetModuleHandleEx(windows.GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, name, &handle); err != nil {
		t.Fatalf("locate the mapped Lance DLL: %v", err)
	}
	var path [32768]uint16
	length, err := windows.GetModuleFileName(handle, &path[0], uint32(len(path)))
	if err != nil || length >= uint32(len(path)) {
		t.Fatalf("read the mapped Lance DLL path: length %d, error %v", length, err)
	}
	mappedPath := windows.UTF16ToString(path[:length])
	mapped, err := os.Stat(mappedPath)
	if err != nil {
		t.Fatalf("stat mapped Lance DLL %q: %v", mappedPath, err)
	}
	expected, err := os.Stat(library.Path)
	if err != nil {
		t.Fatalf("stat selected Lance DLL %q: %v", library.Path, err)
	}
	if !os.SameFile(mapped, expected) {
		t.Fatalf("Windows mapped %q, want the selected DLL %q", mappedPath, library.Path)
	}
}
