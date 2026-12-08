package com.cloudpc.management;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.view.View;

/** Resolution-independent line icons, not font glyphs. */
final class UiIcon extends View {
    private final String kind;
    private final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG);
    UiIcon(Context context,String kind,int color) {
        super(context);this.kind=kind;paint.setColor(color);paint.setStrokeWidth(1.8f);
        paint.setStrokeCap(Paint.Cap.ROUND);paint.setStrokeJoin(Paint.Join.ROUND);
        setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
    }
    void line(Canvas c,float... points) {
        Path p=new Path();p.moveTo(points[0],points[1]);
        for(int i=2;i<points.length;i+=2)p.lineTo(points[i],points[i+1]);c.drawPath(p,paint);
    }
    @Override protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);canvas.save();float size=Math.min(getWidth(),getHeight())*.66f;
        canvas.translate((getWidth()-size)/2,(getHeight()-size)/2);canvas.scale(size/24,size/24);
        paint.setStyle(Paint.Style.STROKE);
        switch(kind) {
            case "＋":line(canvas,12,4,12,20);line(canvas,4,12,20,12);break;
            case "↻":canvas.drawArc(4,4,20,20,40,290,false,paint);line(canvas,16,3,20,5,20,10);break;
            case "↗":
                canvas.save();canvas.rotate(-40,12,12);
                canvas.drawRoundRect(3,8,13,16,4,4,paint);canvas.drawRoundRect(11,8,21,16,4,4,paint);
                canvas.restore();break;
            case "←":line(canvas,20,12,4,12,10,6);line(canvas,4,12,10,18);break;
            case "windows":
                paint.setStyle(Paint.Style.FILL);canvas.drawRect(3,4,11,11,paint);canvas.drawRect(13,3,22,11,paint);
                canvas.drawRect(3,13,11,20,paint);canvas.drawRect(13,13,22,21,paint);break;
            case "android":
                canvas.drawRoundRect(5,7,19,19,3,3,paint);line(canvas,7,6,5,3);line(canvas,17,6,19,3);
                line(canvas,2,9,2,16);line(canvas,22,9,22,16);line(canvas,8,19,8,22);line(canvas,16,19,16,22);
                canvas.drawPoint(9,10,paint);canvas.drawPoint(15,10,paint);break;
            case "headset":canvas.drawRoundRect(2,7,22,17,4,4,paint);line(canvas,6,6,8,3,16,3,18,6);line(canvas,12,8,12,15);break;
            case "✦":canvas.drawRoundRect(3,3,21,18,6,6,paint);line(canvas,7,18,5,22,12,18);
                canvas.drawPoint(8,10,paint);canvas.drawPoint(12,10,paint);canvas.drawPoint(16,10,paint);break;
            case "▣":canvas.drawRoundRect(2,3,22,17,2,2,paint);line(canvas,12,18,12,21);line(canvas,7,22,17,22);break;
            default:line(canvas,6,2,15,2,20,7,20,22,4,22,4,2,6,2);line(canvas,15,2,15,8,20,8);
                line(canvas,8,12,16,12);line(canvas,8,16,14,16);
        }
        canvas.restore();
    }
}
