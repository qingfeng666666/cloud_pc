package com.cloudpc.androidslave;

import java.io.File;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDate;
import java.time.ZoneId;

public final class RuntimeLogFileTest {
    private static void check(boolean value, String reason) {
        if (!value) throw new AssertionError(reason);
    }
    public static void main(String[] args) throws Exception {
        Path root = Files.createTempDirectory("slave-log-test-");
        try {
            File file = root.resolve("slave_runtime.log").toFile();
            RuntimeLogFile log = new RuntimeLogFile(file);
            check(log.tail(100).isEmpty(), "missing file");
            StringBuilder data = new StringBuilder();
            for (int i = 1; i <= 150; i++) data.append("{\"编号\":").append(i).append("}\n");
            Files.writeString(file.toPath(), data);
            String last = log.tail(100);
            check(last.lines().count() == 100, "exactly 100 JSON lines");
            check(last.startsWith("{\"编号\":51}"), "old rows excluded");
            check(last.endsWith("{\"编号\":150}\n"), "latest row retained");
            String longRow = "{\"detail\":\"" + "汉字".repeat(40000) + "\"}";
            Files.writeString(file.toPath(), "old\n" + longRow + "\nend");
            check(log.tail(2).equals(longRow + "\nend"), "UTF-8 and >64KB record preserved without final newline");
            Files.writeString(file.toPath(), "one\ntwo\n");
            check(log.tail(100).equals("one\ntwo\n"), "fewer than 100 records");
            long today = LocalDate.now().atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli();
            log.prepare(today + 1000);
            check(file.exists(), "same day retained");
            Files.writeString(root.resolve("slave_runtime.previous.log"), "obsolete");
            long tomorrow = LocalDate.now().plusDays(1).atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli();
            log.prepare(tomorrow);
            check(!file.exists(), "cross-day old file deleted");
            check(!Files.exists(root.resolve("slave_runtime.previous.log")), "legacy archive removed");
            Files.writeString(file.toPath(), "new day\n");
            log.prepare(tomorrow + 1000);
            check(log.tail(100).equals("new day\n"), "new-day records retained");
            file.setLastModified(today);
            new RuntimeLogFile(file).prepare(tomorrow);
            check(!file.exists(), "restart detects previous-day file");
            System.out.println("RuntimeLogFile: 11 checks passed");
        } finally {
            try (java.util.stream.Stream<Path> paths = Files.walk(root)) {
                for (Path p : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(p);
            }
        }
    }
}
