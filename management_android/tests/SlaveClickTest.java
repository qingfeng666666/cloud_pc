package com.cloudpc.management;

public final class SlaveClickTest {
    public static void main(String[] args) {
        SlaveClick c = new SlaveClick(300);
        if (c.opens("a", 1000)) throw new AssertionError("single");
        if (!c.opens("a", 1200)) throw new AssertionError("double");
        if (c.opens("a", 1300)) throw new AssertionError("third");
        if (c.opens("b", 1350)) throw new AssertionError("different row");
        if (c.opens("b", 1800)) throw new AssertionError("expired");
        c.reset();
        if (c.opens("b", 1850)) throw new AssertionError("navigation reset");
        System.out.println("SLAVE_CLICK_OK");
    }
}
