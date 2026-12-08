package com.cloudpc.management;

import java.io.IOException;
import java.util.Arrays;

/** Bounded MPEG-TS video PES assembler. Transport remains opaque to CloudPC. */
final class TsVideoDemux {
    interface Output { void frame(byte[] annexB,long ptsUs) throws Exception; }
    private final Output output;
    private final byte[] packet=new byte[188]; private int fill,pid=-1,cc=-1,size,expected=-1;
    private byte[] pes=new byte[65536];
    TsVideoDemux(Output output){this.output=output;}
    void feed(byte[] bytes,int count) throws Exception {
        for(int i=0;i<count;i++){
            int b=bytes[i]&255;
            if(fill==0&&b!=71)continue;
            packet[fill++]=(byte)b;
            if(fill==188){fill=0;packet();}
        }
    }
    private void packet() throws Exception {
        int p=((packet[1]&31)<<8)|(packet[2]&255),flags=(packet[3]>>4)&3;
        if((packet[1]&128)!=0){if(p==pid){size=0;cc=-1;}return;}
        if(flags!=1&&flags!=3)return;
        int off=4+(flags==3?1+(packet[4]&255):0);if(off>=188)return;
        boolean start=(packet[1]&64)!=0;
        if(pid<0){
            if(!start||off+4>188||packet[off]!=0||packet[off+1]!=0||packet[off+2]!=1||(packet[off+3]&255)<224||(packet[off+3]&255)>239)return;
            pid=p;
        }
        if(p!=pid)return;
        int seq=packet[3]&15;
        if(cc==seq)return;
        if(cc>=0&&seq!=((cc+1)&15)){size=0;if(!start){cc=seq;return;}}
        cc=seq;
        if(start){if(size>0)emit();size=0;expected=-1;}
        else if(size==0)return;
        int n=188-off;
        if(expected>=0)n=Math.min(n,expected-size);
        if(n<=0)return;
        if(size+n>2*1024*1024)throw new IOException("Video PES exceeds 2 MiB");
        if(size+n>pes.length)pes=Arrays.copyOf(pes,Math.min(2*1024*1024,Math.max(size+n,pes.length*2)));
        System.arraycopy(packet,off,pes,size,n);size+=n;
        if(size>=6&&expected<0){int len=((pes[4]&255)<<8)|(pes[5]&255);if(len>0)expected=6+len;}
        if(expected>0&&size>=expected){size=expected;emit();size=0;expected=-1;}
    }
    private void emit() throws Exception {
        if(size<14||pes[0]!=0||pes[1]!=0||pes[2]!=1||(pes[7]&128)==0)return;
        int header=9+(pes[8]&255);if(header>=size)return;
        long pts=((long)((pes[9]>>1)&7)<<30)|((long)(pes[10]&255)<<22)|((long)((pes[11]&255)>>1)<<15)|((long)(pes[12]&255)<<7)|((pes[13]&255)>>1);
        output.frame(Arrays.copyOfRange(pes,header,size),pts*100/9);
    }
    static byte[] hevcCsd(byte[] data){
        java.io.ByteArrayOutputStream out=new java.io.ByteArrayOutputStream();
        int start=-1,header=-1;
        for(int i=0;i<data.length-3;i++){
            int len=0;
            if(data[i]==0&&data[i+1]==0){if(data[i+2]==1)len=3;else if(data[i+2]==0&&data[i+3]==1)len=4;}
            if(len==0||i+len>=data.length)continue;
            if(start>=0){int type=(data[header]>>1)&63;if(type>=32&&type<=34)out.write(data,start,i-start);}
            start=i;header=i+len;i+=len-1;
        }
        if(start>=0){int type=(data[header]>>1)&63;if(type>=32&&type<=34)out.write(data,start,data.length-start);}
        return out.toByteArray();
    }
}
