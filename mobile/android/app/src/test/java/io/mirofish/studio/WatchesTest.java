package io.mirofish.studio;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;

public class WatchesTest {
    private static final String SERVER = "https://studio.example";
    private static final long NOW = 1_800_000_000_000L, MINUTE = 60_000L;

    private static JSONObject project(String id, String sim, String run, String report) throws Exception {
        return new JSONObject().put("project_id", id).put("name", "项目 " + id).put("status", "graph_completed")
            .put("simulation_id", "sim_1").put("simulation_status", sim)
            .put("simulation_run_status", run == null ? JSONObject.NULL : run).put("simulation_auto_report", run != null)
            .put("report_id", report == null ? JSONObject.NULL : "report_1")
            .put("report_status", report == null ? JSONObject.NULL : report);
    }

    private static Watches.Review look(String watch, long now, JSONObject... projects) throws Exception {
        return Watches.review("a", watch, SERVER, new JSONArray(java.util.Arrays.asList(projects)), now);
    }

    @Test public void tellsEachThingOnceAndStopsAtTheEnd() throws Exception {
        Watches.Review ready = look(Watches.start(SERVER, NOW), NOW,
            project("b", "running", "running", null), project("a", "ready", null, null));
        assertEquals("项目 a", ready.name);
        assertEquals("环境已准备好，等你开跑", ready.text);
        Watches.Review again = look(ready.next, NOW + 2 * MINUTE, project("a", "ready", null, null));
        assertNull(again.text);
        Watches.Review running = look(again.next, NOW + 4 * MINUTE, project("a", "running", "running", null));
        assertNull(running.text);
        Watches.Review done = look(running.next, NOW + 6 * MINUTE, project("a", "completed", "completed", "completed"));
        assertEquals("报告写好了", done.text);
        assertNull(done.next);
    }

    @Test public void waitsForTheAutomaticReport() throws Exception {
        JSONObject finished = project("a", "completed", "completed", null);
        Watches.Review first = look(Watches.start(SERVER, NOW), NOW, finished);
        assertNull(first.text);
        Watches.Review soon = look(first.next, NOW + 9 * MINUTE, finished);
        assertNull(soon.text);
        Watches.Review late = look(soon.next, NOW + 10 * MINUTE, finished);
        assertEquals("推演已完成，报告还没开始写", late.text);
        assertNull(late.next);
        assertEquals("推演已完成", look(Watches.start(SERVER, NOW), NOW, finished.put("simulation_auto_report", false)).text);
    }

    @Test public void dropsWhatIsNoLongerThere() throws Exception {
        JSONObject running = project("a", "running", "running", null);
        assertNotNull(look(Watches.start(SERVER, NOW), NOW, running).next);
        assertNull(look(Watches.start(SERVER, NOW), NOW, project("b", "running", "running", null)).next);
        assertNull(look(Watches.start("https://other.example", NOW), NOW, running).next);
    }

    @Test public void givesUpAfterTwoDays() throws Exception {
        String watch = Watches.start(SERVER, NOW);
        assertFalse(Watches.over(watch, NOW + 47 * 60 * MINUTE));
        assertTrue(Watches.over(watch, NOW + 49 * 60 * MINUTE));
        assertTrue(Watches.over("写坏了", NOW));
    }
}
