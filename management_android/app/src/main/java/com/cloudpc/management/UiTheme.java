package com.cloudpc.management;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/** Native, density-independent blue/white components; no bitmap UI or extra dependencies. */
final class UiTheme {
    static final int BLUE=0xff1677ff, INK=0xff122344, MUTED=0xff75839a,
        BACKGROUND=0xfff3f7fc, BORDER=0xffe3ecf7, GREEN=0xff16a56b;
    static int dp(Context c,int n) { return Math.round(n*c.getResources().getDisplayMetrics().density); }
    static GradientDrawable shape(Context c,int color,int border,int radius) {
        GradientDrawable d=new GradientDrawable(); d.setColor(color); d.setCornerRadius(dp(c,radius));
        if(border!=0)d.setStroke(dp(c,1),border); return d;
    }
    static void surface(View v,int color,int border) {
        v.setBackground(shape(v.getContext(),color,border,16));
        if(color==0xffffffff) {
            v.setElevation(dp(v.getContext(),1));
            v.setOutlineAmbientShadowColor(0xffbccfe8);v.setOutlineSpotShadowColor(0xffbccfe8);
        }
    }
    static void clickable(View v,Runnable action) {
        v.setClickable(true); v.setFocusable(true);
        v.setForeground(new RippleDrawable(ColorStateList.valueOf(0x221677ff),null,
            shape(v.getContext(),0xffffffff,0,16)));
        v.setOnClickListener(w->action.run());
    }
    static TextView text(Context c,String text,int size,int color,boolean bold) {
        TextView v=new TextView(c); v.setText(text); v.setTextSize(size); v.setTextColor(color);
        v.setFontFeatureSettings("kern");
        if(bold)v.setTypeface(Typeface.DEFAULT,Typeface.BOLD);
        return v;
    }
    static LinearLayout box(Context c,boolean vertical,int padding) {
        LinearLayout v=new LinearLayout(c); v.setOrientation(vertical?LinearLayout.VERTICAL:LinearLayout.HORIZONTAL);
        v.setPadding(dp(c,padding),dp(c,padding),dp(c,padding),dp(c,padding)); return v;
    }
    static void spaced(LinearLayout parent,View child,int height) {
        LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(-1,height<0?height:dp(parent.getContext(),height));
        p.bottomMargin=dp(parent.getContext(),8); parent.addView(child,p);
    }
    static void button(Button v) {
        Context c=v.getContext(); v.setAllCaps(false); v.setTextSize(14);
        v.setTextColor(new ColorStateList(new int[][]{new int[]{-android.R.attr.state_enabled},new int[]{}},
            new int[]{MUTED,BLUE}));
        v.setMinWidth(0);v.setMinimumWidth(0);v.setMinHeight(dp(c,44));v.setMinimumHeight(dp(c,44));
        v.setPadding(dp(c,10),dp(c,6),dp(c,10),dp(c,6));
        v.setBackground(new RippleDrawable(ColorStateList.valueOf(0x221677ff),shape(c,0xffeef5ff,BORDER,8),null));
        v.setStateListAnimator(null);
    }
    static View tile(Context c,String symbol,String title,String subtitle,boolean primary,Runnable action) {
        LinearLayout v=box(c,true,10);v.setGravity(Gravity.CENTER);
        if(primary){
            GradientDrawable gradient=new GradientDrawable(GradientDrawable.Orientation.TL_BR,new int[]{0xff399eff,0xff0964f5});
            gradient.setCornerRadius(dp(c,16));v.setBackground(gradient);
        }else surface(v,0xffffffff,BORDER);
        UiIcon icon=new UiIcon(c,symbol,primary?0xffffffff:BLUE);
        v.addView(icon,new LinearLayout.LayoutParams(dp(c,42),dp(c,36)));
        TextView heading=text(c,title,15,primary?0xffffffff:INK,true);heading.setGravity(Gravity.CENTER);v.addView(heading);
        TextView sub=text(c,subtitle,11,primary?0xffe1efff:MUTED,false);sub.setGravity(Gravity.CENTER);v.addView(sub);
        clickable(v,action);v.setContentDescription(title+"，"+subtitle);return v;
    }
    static LinearLayout entry(Context c,String symbol,String title,String subtitle,String detail,int accent,Runnable action) {
        LinearLayout row=box(c,false,12);row.setGravity(Gravity.CENTER_VERTICAL);surface(row,0xffffffff,BORDER);
        UiIcon icon=new UiIcon(c,symbol,accent);surface(icon,0xffeef5ff,0);
        LinearLayout.LayoutParams ip=new LinearLayout.LayoutParams(dp(c,38),dp(c,42));ip.rightMargin=dp(c,10);row.addView(icon,ip);
        LinearLayout texts=box(c,true,0);
        TextView name=text(c,title,16,INK,true);name.setMaxLines(2);name.setEllipsize(TextUtils.TruncateAt.END);texts.addView(name);
        TextView sub=text(c,subtitle,12,MUTED,false);sub.setSingleLine(true);sub.setEllipsize(TextUtils.TruncateAt.END);texts.addView(sub);
        if(!detail.isEmpty()) {TextView d=text(c,detail,12,MUTED,false); d.setPadding(0,dp(c,4),0,0);texts.addView(d);}
        row.addView(texts,new LinearLayout.LayoutParams(0,-2,1));
        TextView arrow=text(c,"›",28,MUTED,false);arrow.setPadding(dp(c,8),0,0,0);row.addView(arrow);
        clickable(row,action);return row;
    }
}
