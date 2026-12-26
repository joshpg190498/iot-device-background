package system

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestWorkload_ReadsState(t *testing.T) {
	p := filepath.Join(t.TempDir(), "state.json")
	os.WriteFile(p, []byte(`{"ts":1,"phase":"peak","targetPct":80,"cpuPct":78.5,"ips":1200,"latencyP95Ms":1.2,"batch":64,"memMB":90,"model":"bootstrap","profile":"cycle"}`), 0o644)
	workloadStateFile = p
	w, err := getWorkload()
	if err != nil {
		t.Fatal(err)
	}
	if w["phase"] != "peak" || w["targetPct"].(float64) != 80 || w["cpuPct"].(float64) != 78.5 {
		t.Fatalf("unexpected %v", w)
	}
}

func TestWorkload_StaleOrMissing(t *testing.T) {
	p := filepath.Join(t.TempDir(), "state.json")
	workloadStateFile = p
	if _, err := getWorkload(); err == nil {
		t.Fatal("missing file must fail")
	}
	os.WriteFile(p, []byte(`{"phase":"base"}`), 0o644)
	old := time.Now().Add(-time.Minute)
	os.Chtimes(p, old, old)
	if _, err := getWorkload(); err == nil {
		t.Fatal("stale state must fail")
	}
}
