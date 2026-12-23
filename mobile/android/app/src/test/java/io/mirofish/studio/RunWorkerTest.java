package io.mirofish.studio;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class RunWorkerTest {
    /** 安卓 16 的上限：{系统给的状态, 时间窗口（小时）, 窗口内最多几次}。 */
    private static final int[][] LIMITS = {{10, 1, 75}, {20, 4, 10}, {30, 12, 8}, {40, 24, 3}};

    @Test public void staysWithinWhatTheSystemAllows() {
        for (int[] limit : LIMITS) {
            long runs = limit[1] * 60L / RunWorker.minutes(limit[0]) + 1;
            assertTrue(limit[0] + ": " + runs, runs <= limit[2]);
        }
    }

    @Test public void looksOftenWhileTheAppIsInUse() {
        assertEquals(2, RunWorker.minutes(0));
        assertEquals(2, RunWorker.minutes(5));
        assertEquals(2, RunWorker.minutes(10));
        assertEquals(490, RunWorker.minutes(45));
    }
}
