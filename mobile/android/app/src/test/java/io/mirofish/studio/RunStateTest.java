package io.mirofish.studio;

import static io.mirofish.studio.RunState.Event.*;
import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class RunStateTest {
    private static RunState.Event of(String sim, String run, String report, boolean auto) {
        return RunState.of("graph_completed", true, sim, run, report, auto, 0);
    }

    @Test public void followsTheWholePipeline() {
        assertEquals(NONE, RunState.of("graph_building", false, "", "", "", false, 0));
        assertEquals(GRAPH_FAILED, RunState.of("failed", false, "", "", "", false, 0));
        assertEquals(NONE, RunState.of("graph_completed", false, "", "", "", false, 0));
        assertEquals(NONE, of("preparing", "", "", false));
        assertEquals(PREPARE_FAILED, of("failed", "", "", false));
        assertEquals(READY, of("ready", "", "", false));
        assertEquals(NONE, of("running", "running", "", true));
        assertEquals(NONE, of("stopping", "stopping", "", true));
        assertEquals(RUN_FAILED, of("failed", "failed", "", true));
    }

    @Test public void reportsTheEndOfARun() {
        assertEquals(RUN_COMPLETED, of("completed", "completed", "", false));
        assertEquals(RUN_ENDED_EARLY, of("stopped", "stopped", "", true));
        assertEquals(AWAIT_REPORT, of("completed", "completed", "", true));
        assertEquals(REPORT_MISSING, RunState.of("graph_completed", true, "completed", "completed", "", true, RunState.REPORT_GRACE_MS));
        assertEquals(NONE, of("completed", "completed", "generating", true));
        assertEquals(REPORT_DONE, of("completed", "completed", "completed", true));
        assertEquals(REPORT_FAILED, of("completed", "completed", "failed", true));
    }
}
