package com.cloudpc.androidslave;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;

/** Android-independent daily cleanup and complete UTF-8 JSON-line preview. */
final class RuntimeLogFile {
    private final File file;
    private LocalDate day;
    RuntimeLogFile(File file) { this.file = file; }

    synchronized void prepare(long now) throws IOException {
        ZoneId zone = ZoneId.systemDefault();
        LocalDate today = Instant.ofEpochMilli(now).atZone(zone).toLocalDate();
        if (day == null) day = file.exists()
            ? Instant.ofEpochMilli(file.lastModified()).atZone(zone).toLocalDate() : today;
        File previous = new File(file.getParentFile(), "slave_runtime.previous.log");
        if (previous.exists() && !previous.delete()) throw new IOException("Cannot delete obsolete log");
        if (!today.equals(day)) {
            if (file.exists() && !file.delete()) throw new IOException("Cannot reset previous day's log");
            day = today;
        }
    }

    synchronized String tail(int limit) throws IOException {
        if (limit < 1 || !file.exists()) return "";
        try (RandomAccessFile in = new RandomAccessFile(file, "r")) {
            long end = in.length(), pos = end, start = 0;
            int lines = 0;
            byte[] block = new byte[8192];
            boolean found = false;
            while (pos > 0 && !found) {
                int size = (int)Math.min(block.length, pos);
                pos -= size;
                in.seek(pos); in.readFully(block, 0, size);
                for (int i = size - 1; i >= 0; i--) {
                    if (block[i] == '\n' && pos + i != end - 1 && ++lines == limit) {
                        start = pos + i + 1; found = true; break;
                    }
                }
            }
            byte[] bytes = new byte[Math.toIntExact(end - start)];
            in.seek(start); in.readFully(bytes);
            return new String(bytes, StandardCharsets.UTF_8);
        }
    }
}
