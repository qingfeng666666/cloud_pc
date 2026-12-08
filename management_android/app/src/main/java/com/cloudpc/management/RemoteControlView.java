package com.cloudpc.management;

import android.app.Activity;
import android.app.AlertDialog;
import android.os.Handler;
import android.os.Looper;
import android.view.*;
import android.widget.*;
import android.graphics.Color;
import androidx.media3.ui.AspectRatioFrameLayout;
import org.json.*;
import java.util.ArrayDeque;

/** Fullscreen video with bounded, ordered input batches. No window-management UI. */
final class RemoteControlView extends FrameLayout {
    interface Api { void call(JSONObject body, MainActivity.Completion done); }
    final Activity activity; final Api api; final String session; final Runnable exit;
    final Handler ui=new Handler(Looper.getMainLooper());
    final LiveVideoDecoder player; final SurfaceView video; final TextView status;
    final ArrayDeque<JSONObject> events=new ArrayDeque<>();
    final int sourceWidth,sourceHeight;
    long lastStats=android.os.SystemClock.elapsedRealtime();
    String decoder="unknown"; boolean lowLatency;
    boolean sending,closed,pressed; int pressedButton=1;
    final Runnable heartbeat=new Runnable(){public void run(){
        if(closed)return;
        if(!sending&&events.isEmpty())call("input",new JSONArray(),(r,e)->{if(closed)return;if(e!=null||r==null||!r.optBoolean("ok"))fail(e!=null?e:"控制连接已断开");else reportStats(r);});
        ui.postDelayed(this,5000);
    }};
    RemoteControlView(Activity context,JSONObject result,Api api,Runnable exit) throws JSONException {
        super(context);activity=context;this.api=api;this.exit=exit;session=result.getString("session_id");
        sourceWidth=result.getInt("width");sourceHeight=result.getInt("height");setBackgroundColor(Color.BLACK);
        video=new SurfaceView(context);
        AspectRatioFrameLayout frame=new AspectRatioFrameLayout(context);frame.setAspectRatio((float)sourceWidth/sourceHeight);
        frame.addView(video,new FrameLayout.LayoutParams(-1,-1));
        addView(frame,new FrameLayout.LayoutParams(-1,-1,Gravity.CENTER));
        View touch=new View(context);addView(touch,new FrameLayout.LayoutParams(-1,-1));
        touch.setOnTouchListener((v,e)->{
            if(closed)return true;
            int action=e.getActionMasked();
            if(action==MotionEvent.ACTION_DOWN){
                if(!move(e.getX(),e.getY()))return true;
                pressed=true;button(true);
            }else if(action==MotionEvent.ACTION_MOVE&&pressed)move(e.getX(),e.getY());
            else if((action==MotionEvent.ACTION_UP||action==MotionEvent.ACTION_CANCEL)&&pressed){move(e.getX(),e.getY());button(false);pressed=false;}
            return true;
        });
        LinearLayout toolbar=new LinearLayout(context);toolbar.setGravity(Gravity.CENTER_VERTICAL);toolbar.setBackgroundColor(0xb0000000);
        Button back=new Button(context);back.setText("退出远控");back.setOnClickListener(v->exit.run());toolbar.addView(back);
        Button right=new Button(context);right.setText("左键");right.setOnClickListener(v->{if(!pressed){pressedButton=pressedButton==1?3:1;right.setText(pressedButton==1?"左键":"右键");}});toolbar.addView(right);
        Button keyboard=new Button(context);keyboard.setText("输入");keyboard.setOnClickListener(v->paste());toolbar.addView(keyboard);
        Button enter=new Button(context);enter.setText("Enter");enter.setOnClickListener(v->{key("Return",true);key("Return",false);});toolbar.addView(enter);
        status=new TextView(context);status.setTextColor(Color.WHITE);status.setText("正在连接视频…");toolbar.addView(status,new LinearLayout.LayoutParams(0,-2,1));
        FrameLayout.LayoutParams top=new FrameLayout.LayoutParams(-1,-2,Gravity.TOP);addView(toolbar,top);
        int encodedWidth=1280,encodedHeight=Math.max(2,Math.round(1280f*sourceHeight/sourceWidth/2)*2);
        player=new LiveVideoDecoder(result.getString("video_url"),encodedWidth,encodedHeight,new LiveVideoDecoder.Listener(){
            public void ready(String name,boolean low){ui.post(()->{decoder=name;lowLatency=low;RuntimeLog.write("remote_decoder",name+" direct=true low_latency="+low,null);if(!closed)status.setText("实时解码已连接");});}
            public void error(String message){ui.post(()->fail(message));}
        });
        video.getHolder().setFixedSize(encodedWidth,encodedHeight);
        video.getHolder().addCallback(new SurfaceHolder.Callback(){
            public void surfaceCreated(SurfaceHolder holder){player.start(holder.getSurface());}
            public void surfaceChanged(SurfaceHolder holder,int format,int width,int height){}
            public void surfaceDestroyed(SurfaceHolder holder){player.close();}
        });
        if(result.has("input_url"))inputChannel=new RemoteInputChannel(result.getString("input_url"),
            (older,newer)->("move".equals(older.optString("type"))&&"move".equals(newer.optString("type")))||com.cloudpc.input.GamepadCapture.coalesces(older,newer),
            new RemoteInputChannel.Listener(){public void reply(JSONObject r){reportStats(r);}public void error(String message){fail(message);}});
        if(com.cloudpc.input.GamepadCapture.supported(result.optJSONArray("input_extensions")))gamepad=new com.cloudpc.input.GamepadCapture(context,this::enqueue);ui.postDelayed(heartbeat,5000);setFocusableInTouchMode(true);requestFocus();
    }
    com.cloudpc.input.GamepadCapture gamepad; RemoteInputChannel inputChannel;
    StreamWifiMode wifiMode;
    @Override protected void onAttachedToWindow(){super.onAttachedToWindow();if(!closed&&wifiMode==null)wifiMode=new StreamWifiMode(activity);}
    @Override protected void onDetachedFromWindow(){if(wifiMode!=null){wifiMode.close();wifiMode=null;}super.onDetachedFromWindow();}
    boolean handleMotion(MotionEvent e){return !closed&&gamepad!=null&&gamepad.motion(e);}
    void call(String action,JSONArray batch,MainActivity.Completion done){
        try{JSONObject body=new JSONObject().put("action",action).put("target","host").put("session_id",session);if(batch!=null)body.put("events",batch);api.call(body,done);}
        catch(Exception ex){fail(ex.getMessage());}
    }
    boolean move(float x,float y){
        float ratio=(float)sourceWidth/sourceHeight,w=getWidth(),h=getHeight();
        float vw=w,vh=w/ratio;if(vh>h){vh=h;vw=h*ratio;}
        float nx=(x-(w-vw)/2)/vw,ny=(y-(h-vh)/2)/vh;
        if(!pressed&&(nx<0||nx>1||ny<0||ny>1))return false;
        try{enqueue(new JSONObject().put("type","move").put("x",Math.max(0,Math.min(1,nx))).put("y",Math.max(0,Math.min(1,ny))));}catch(Exception ignored){}
        return true;
    }
    void button(boolean down){try{enqueue(new JSONObject().put("type","button").put("button",pressedButton).put("down",down));}catch(Exception ignored){}}
    void key(String key,boolean down){try{enqueue(new JSONObject().put("type","key").put("key",key).put("down",down));}catch(Exception ignored){}}
    void enqueue(JSONObject event){
        if(closed)return;
        if(inputChannel!=null){inputChannel.send(event);return;}
        if("move".equals(event.optString("type"))&&!events.isEmpty()&&"move".equals(events.peekLast().optString("type")))events.removeLast();
        if(!events.isEmpty()&&com.cloudpc.input.GamepadCapture.coalesces(events.peekLast(),event))events.removeLast();
        if(events.size()>=128){fail("控制输入积压，已停止远控");return;}
        events.addLast(event);flush();
    }
    void flush(){
        if(sending||closed||events.isEmpty())return;
        JSONArray batch=new JSONArray();while(!events.isEmpty()&&batch.length()<32)batch.put(events.removeFirst());sending=true;
        call("input",batch,(r,e)->{sending=false;if(closed)return;if(e!=null||r==null||!r.optBoolean("ok")){fail(e!=null?e:r==null?"控制无响应":r.optString("error"));return;}reportStats(r);flush();});
    }
    void reportStats(JSONObject response){
        long now=android.os.SystemClock.elapsedRealtime();
        if(closed||now-lastStats<5000)return;
        JSONObject clock=response.optJSONObject("video_clock");
        long elapsed=now-lastStats;lastStats=now;
        double fps=player.frames.getAndSet(0)*1000.0/elapsed;
        long position=player.positionMs(),ahead=player.queueMs();
        double lag=-1;
        if(clock!=null&&clock.optLong("sample_age_ms",99999)<1000)
            lag=clock.optDouble("media_ms")+clock.optLong("sample_age_ms")-position;
        RuntimeLog.write("remote_video_stats","output_fps="+String.format(java.util.Locale.ROOT,"%.1f",fps)+" buffer_ms="+ahead+" play_ms="+position+" estimated_source_lead_ms="+Math.round(lag)+" decode_ms="+(player.decodeUs/1000.0)+" renderer=direct low_latency="+lowLatency+" decoder="+decoder,null);
        if(player.renderedPtsUs>=0)status.setText(String.format(java.util.Locale.ROOT,"视频 %.0f fps · 缓冲 %d ms",fps,ahead));
    }
    void paste(){
        EditText input=new EditText(activity);input.setHint("输入文字后粘贴到软件当前输入位置");
        new AlertDialog.Builder(activity).setTitle("远程输入").setView(input).setPositiveButton("输入",(d,w)->{
            try{enqueue(new JSONObject().put("type","text").put("text",input.getText().toString()));}catch(Exception ignored){}
        }).setNegativeButton("取消",null).show();
    }
    boolean handleKey(KeyEvent e){
        if(e.getKeyCode()==KeyEvent.KEYCODE_BACK || activity.getCurrentFocus() instanceof EditText)return false;
        String name=null;int code=e.getKeyCode();
        if(gamepad!=null&&gamepad.key(e))return true;
        if(code>=KeyEvent.KEYCODE_A&&code<=KeyEvent.KEYCODE_Z)name=String.valueOf((char)('a'+code-KeyEvent.KEYCODE_A));
        else if(code>=KeyEvent.KEYCODE_0&&code<=KeyEvent.KEYCODE_9)name=String.valueOf((char)('0'+code-KeyEvent.KEYCODE_0));
        else switch(code){case KeyEvent.KEYCODE_ENTER:name="Return";break;case KeyEvent.KEYCODE_DEL:name="BackSpace";break;case KeyEvent.KEYCODE_TAB:name="Tab";break;case KeyEvent.KEYCODE_ESCAPE:name="Escape";break;case KeyEvent.KEYCODE_SPACE:name="space";break;case KeyEvent.KEYCODE_CTRL_LEFT:name="Control_L";break;case KeyEvent.KEYCODE_SHIFT_LEFT:name="Shift_L";break;case KeyEvent.KEYCODE_ALT_LEFT:name="Alt_L";break;case KeyEvent.KEYCODE_DPAD_UP:name="Up";break;case KeyEvent.KEYCODE_DPAD_DOWN:name="Down";break;case KeyEvent.KEYCODE_DPAD_LEFT:name="Left";break;case KeyEvent.KEYCODE_DPAD_RIGHT:name="Right";break;default:return false;}
        if(e.getAction()==KeyEvent.ACTION_DOWN||e.getAction()==KeyEvent.ACTION_UP)key(name,e.getAction()==KeyEvent.ACTION_DOWN);return true;
    }
    boolean notified;
    void fail(String message){
        if(closed)return;
        RuntimeLog.write("remote_failure",message,null);
        status.setText(message);close();
        if(!notified&&!activity.isFinishing()){
            notified=true;
            new AlertDialog.Builder(activity).setTitle("远控已停止").setMessage(message+"\n请返回重新连接，未自动重发任何控制输入。")
                .setPositiveButton("返回",(d,w)->exit.run()).show();
        }
    }
    void close(){
        if(closed)return;RuntimeLog.write("remote_close","session="+session,null);closed=true;if(wifiMode!=null){wifiMode.close();wifiMode=null;}ui.removeCallbacks(heartbeat);if(gamepad!=null)gamepad.close();if(inputChannel!=null)inputChannel.close();events.clear();player.close();
        call("stop",null,(r,e)->{});
    }
}
