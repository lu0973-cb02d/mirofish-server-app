package io.mirofish.studio;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** 每个要盯的项目存一条记录：盯到什么时候、上次提醒了什么。纯函数，便于测试。 */
final class Watches {
    static final long MAX_MS = 48 * 60 * 60 * 1000L;

    /** 看过一条记录之后：next 是要存回去的新记录，不用再盯了就是 null；text 是要发的提醒，没有就是 null。 */
    static final class Review {
        static final Review DROP = new Review(null, null, null);
        final String next, name, text;
        Review(String next, String name, String text) { this.next = next; this.name = name; this.text = text; }
    }

    static String start(String server, boolean autoReport, long now) throws JSONException {
        return new JSONObject().put("server", server).put("autoReport", autoReport).put("until", now + MAX_MS).toString();
    }

    static boolean over(String watch, long now) {
        try { return now > new JSONObject(watch).getLong("until"); } catch (JSONException e) { return true; }
    }

    /** projects 是 /studio-api/records 返回的全部项目。 */
    static Review review(String id, String watch, String server, JSONArray projects, long now) throws JSONException {
        JSONObject state = new JSONObject(watch), p = null;
        for (int i = 0; i < projects.length() && p == null; i++)
            if (projects.getJSONObject(i).optString("project_id").equals(id)) p = projects.getJSONObject(i);
        // 项目已删除，或者换了服务器
        if (p == null || !server.equals(state.getString("server"))) return Review.DROP;
        long since = state.optLong("since", 0);
        RunState.Event event = RunState.of(text(p, "status"), !text(p, "simulation_id").isEmpty(),
            text(p, "simulation_status"), text(p, "simulation_run_status"),
            text(p, "report_id").isEmpty() ? "" : text(p, "report_status"),
            state.getBoolean("autoReport"), since == 0 ? 0 : now - since);
        state.put("since", event == RunState.Event.AWAIT_REPORT ? (since == 0 ? now : since) : 0);
        boolean tell = event.text != null && !event.name().equals(state.optString("told"));
        if (tell) state.put("told", event.name());
        return new Review(event.end ? null : state.toString(), text(p, "name"), tell ? event.text : null);
    }

    // JSON 的 null 用 optString 会变成 "null"
    private static String text(JSONObject o, String key) { return o.isNull(key) ? "" : o.optString(key); }
}
