// Radar threshold evaluator: reads a snapshot JSON document from stdin
// and writes alert JSON to stdout. It mirrors the Python radar core so
// a future fast Go sidecar can evaluate sweeps without the API process.
// NOTE: written and documented, but not built or tested in the current
// environment (no Go toolchain there); the tested core is Python.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"sort"
)

type Snapshot struct {
	Database struct {
		Status    string  `json:"status"`
		LatencyMs float64 `json:"latency_ms"`
	} `json:"database"`
	Queue struct {
		Queued                  int      `json:"queued"`
		OldestQueuedAgeMinutes  *float64 `json:"oldest_queued_age_minutes"`
	} `json:"queue"`
	Tasks struct {
		FailedLast24h int `json:"failed_last_24h"`
		StaleRunning  int `json:"stale_running"`
	} `json:"tasks"`
	Server struct {
		ErrorRatePercent float64 `json:"error_rate_percent"`
	} `json:"server"`
}

type Thresholds struct {
	QueueWarn              float64 `json:"queue_warn"`
	QueueCritical          float64 `json:"queue_critical"`
	Failed24hWarn          float64 `json:"failed_24h_warn"`
	Failed24hCritical      float64 `json:"failed_24h_critical"`
	ErrorRateWarnPercent   float64 `json:"error_rate_warn_percent"`
	ErrorRateCriticalPct   float64 `json:"error_rate_critical_percent"`
	DBLatencyWarnMs        float64 `json:"db_latency_warn_ms"`
	DBLatencyCriticalMs    float64 `json:"db_latency_critical_ms"`
}

type Input struct {
	Snapshot   Snapshot   `json:"snapshot"`
	Thresholds Thresholds `json:"thresholds"`
}

type Alert struct {
	Code     string  `json:"code"`
	Severity string  `json:"severity"`
	Value    float64 `json:"value"`
	Limit    float64 `json:"threshold"`
}

func check(alerts []Alert, code string, value, warn, critical float64) []Alert {
	switch {
	case value >= critical:
		return append(alerts, Alert{code, "critical", value, critical})
	case value >= warn:
		return append(alerts, Alert{code, "warning", value, warn})
	default:
		return alerts
	}
}

// Evaluate turns one snapshot into alerts, critical first.
func Evaluate(in Input) []Alert {
	alerts := []Alert{}
	t := in.Thresholds
	if in.Snapshot.Database.Status != "connected" {
		alerts = append(alerts, Alert{"database_unavailable", "critical", 0, 0})
	}
	alerts = check(alerts, "db_latency", in.Snapshot.Database.LatencyMs,
		t.DBLatencyWarnMs, t.DBLatencyCriticalMs)
	alerts = check(alerts, "queue_size", float64(in.Snapshot.Queue.Queued),
		t.QueueWarn, t.QueueCritical)
	alerts = check(alerts, "failed_24h", float64(in.Snapshot.Tasks.FailedLast24h),
		t.Failed24hWarn, t.Failed24hCritical)
	alerts = check(alerts, "error_rate", in.Snapshot.Server.ErrorRatePercent,
		t.ErrorRateWarnPercent, t.ErrorRateCriticalPct)
	if in.Snapshot.Tasks.StaleRunning > 0 {
		alerts = append(alerts, Alert{"stale_running", "warning",
			float64(in.Snapshot.Tasks.StaleRunning), 0})
	}
	sort.SliceStable(alerts, func(i, j int) bool {
		return alerts[i].Severity == "critical" &&
			alerts[j].Severity != "critical"
	})
	return alerts
}

func main() {
	raw, err := io.ReadAll(os.Stdin)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	var in Input
	if err := json.Unmarshal(raw, &in); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	out, _ := json.Marshal(map[string][]Alert{"alerts": Evaluate(in)})
	fmt.Println(string(out))
}
