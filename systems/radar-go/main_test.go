package main

import "testing"

func healthyInput() Input {
	var in Input
	in.Snapshot.Database.Status = "connected"
	in.Snapshot.Database.LatencyMs = 5
	in.Thresholds = Thresholds{
		QueueWarn: 10, QueueCritical: 50,
		Failed24hWarn: 3, Failed24hCritical: 10,
		ErrorRateWarnPercent: 10, ErrorRateCriticalPct: 25,
		DBLatencyWarnMs: 250, DBLatencyCriticalMs: 1000,
	}
	return in
}

func TestHealthySnapshotHasNoAlerts(t *testing.T) {
	if alerts := Evaluate(healthyInput()); len(alerts) != 0 {
		t.Fatalf("expected no alerts, got %v", alerts)
	}
}

func TestCriticalQueueAndDatabase(t *testing.T) {
	in := healthyInput()
	in.Snapshot.Queue.Queued = 99
	in.Snapshot.Database.Status = "unavailable"
	alerts := Evaluate(in)
	if len(alerts) != 2 || alerts[0].Severity != "critical" {
		t.Fatalf("expected two critical alerts first, got %v", alerts)
	}
}

func TestWarningErrorRate(t *testing.T) {
	in := healthyInput()
	in.Snapshot.Server.ErrorRatePercent = 12
	alerts := Evaluate(in)
	if len(alerts) != 1 || alerts[0].Code != "error_rate" ||
		alerts[0].Severity != "warning" {
		t.Fatalf("expected error_rate warning, got %v", alerts)
	}
}
