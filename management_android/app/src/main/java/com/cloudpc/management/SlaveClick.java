package com.cloudpc.management;

/** First click connects; second click of the same row opens without reconnecting. */
final class SlaveClick {
    final long interval;
    String key;
    long at;
    SlaveClick(long interval) { this.interval = interval; }
    void reset() { key = null; }
    boolean opens(String next, long now) {
        if (next.equals(key) && now >= at && now - at <= interval) {
            reset(); return true;
        }
        key = next; at = now; return false;
    }
}
