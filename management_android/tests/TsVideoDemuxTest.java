package com.cloudpc.management;
import java.nio.file.*;
import java.io.*;
import java.security.*;
import java.util.*;
public final class TsVideoDemuxTest {
    static byte[] run(byte[] source,int chunk,String file) throws Exception {
        MessageDigest digest=MessageDigest.getInstance("SHA-256");long[] last={-1};int[] frames={0},csd={0};
        try(OutputStream out=new FileOutputStream(file)){
            TsVideoDemux demux=new TsVideoDemux((bytes,pts)->{
                if(last[0]>=0&&pts<last[0])throw new AssertionError("PTS moved backwards");
                if(frames[0]==0)csd[0]=TsVideoDemux.hevcCsd(bytes).length;
                last[0]=pts;frames[0]++;digest.update(bytes);out.write(bytes);
            });
            for(int at=0;at<source.length;at+=chunk){int n=Math.min(chunk,source.length-at);demux.feed(Arrays.copyOfRange(source,at,at+n),n);}
        }
        if(frames[0]<100||csd[0]==0)throw new AssertionError("Missing video frames or HEVC configuration");
        System.out.println("chunk="+chunk+" frames="+frames[0]+" csd="+csd[0]+" last_pts_us="+last[0]);return digest.digest();
    }
    public static void main(String[] args) throws Exception {
        byte[] source=Files.readAllBytes(Paths.get(args[0]));
        byte[] a=run(source,17,args[1]),b=run(source,8192,args[1]+".other");
        if(!Arrays.equals(a,b))throw new AssertionError("Output differs with TCP read boundaries");
        System.out.println("PASS: real-stream demux and arbitrary read boundaries");
    }
}
