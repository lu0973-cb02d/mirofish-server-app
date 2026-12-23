package io.mirofish.studio;

/** 根据 /studio-api/records 里一个项目的状态，判断该发什么提醒。纯函数，便于测试。 */
final class RunState {
    /** 推演跑完后，自动写报告这么久还没开始，就当作没启动。 */
    static final long REPORT_GRACE_MS = 10 * 60 * 1000L;

    enum Event {
        NONE(null, false),
        GRAPH_FAILED("图谱构建失败", true),
        PREPARE_FAILED("环境准备失败", true),
        READY("环境已准备好，等你开跑", false),
        RUN_FAILED("推演失败", true),
        RUN_COMPLETED("推演已完成", true),
        RUN_ENDED_EARLY("推演提前结束", true),
        AWAIT_REPORT(null, false),
        REPORT_MISSING("推演已完成，报告还没开始写", true),
        REPORT_DONE("报告写好了", true),
        REPORT_FAILED("报告生成失败", true);

        final String text;
        /** 到这一步就不用再盯了。 */
        final boolean end;
        Event(String text, boolean end) { this.text = text; this.end = end; }
    }

    /** 缺的字段传空字符串。waitedMs 是发现推演跑完、报告还没出现以来过了多久。 */
    static Event of(String project, boolean hasSimulation, String sim, String run, String report,
                    boolean autoReport, long waitedMs) {
        if (project.equals("failed")) return Event.GRAPH_FAILED;
        if (!project.equals("graph_completed") || !hasSimulation) return Event.NONE;
        // 重新准备环境时，上一次推演的结果不再作数
        if (run.isEmpty() || run.equals("idle") || sim.equals("preparing")) {
            if (sim.equals("failed")) return Event.PREPARE_FAILED;
            return sim.equals("ready") ? Event.READY : Event.NONE;
        }
        if (run.equals("failed")) return Event.RUN_FAILED;
        if (!run.equals("completed") && !run.equals("stopped")) return Event.NONE;
        if (report.equals("completed")) return Event.REPORT_DONE;
        if (report.equals("failed")) return Event.REPORT_FAILED;
        if (!report.isEmpty()) return Event.NONE;
        if (run.equals("stopped")) return Event.RUN_ENDED_EARLY;
        if (!autoReport) return Event.RUN_COMPLETED;
        return waitedMs < REPORT_GRACE_MS ? Event.AWAIT_REPORT : Event.REPORT_MISSING;
    }
}
