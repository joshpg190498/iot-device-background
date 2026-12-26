package system

import (
	"encoding/json"
	"fmt"
	"os"
	"time"
)

// Workload of the experimental inference service (experiments/workload): what the
// device was asked to serve and what it really used. Ground truth of the experiments
// (when there was a demand peak); the health formula never uses it. Devices without
// the service have no state file and publish nothing (reading inactive by default).

// workloadStateFile is a variable only so tests can point it elsewhere.
var workloadStateFile = "/opt/fedsbc/var/workload/state.json"

// workloadMaxAge: older state means the service is not running.
const workloadMaxAge = 30 * time.Second

func getWorkload() (map[string]interface{}, error) {
	path := workloadStateFile
	st, err := os.Stat(path)
	if err != nil {
		return nil, fmt.Errorf("servicio de inferencia sin estado (%s): %w", path, err)
	}
	if age := time.Since(st.ModTime()); age > workloadMaxAge {
		return nil, fmt.Errorf("estado del servicio de inferencia desactualizado (%s)", age.Round(time.Second))
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var s map[string]interface{}
	if err := json.Unmarshal(raw, &s); err != nil {
		return nil, fmt.Errorf("estado del servicio de inferencia inválido: %w", err)
	}
	out := map[string]interface{}{}
	for _, k := range []string{"profile", "phase", "targetPct", "cpuPct", "ips", "latencyP95Ms", "batch", "memMB", "model"} {
		out[k] = s[k]
	}
	return out, nil
}
