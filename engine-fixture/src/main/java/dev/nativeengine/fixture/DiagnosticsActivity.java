package dev.nativeengine.fixture;

import android.app.Activity;
import android.content.Context;
import android.os.Bundle;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONObject;

public final class DiagnosticsActivity extends Activity {
    private FixtureSampler sampler;
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state); sampler=new FixtureSampler(this);
        LinearLayout page=NotebookUi.page(this),header=NotebookUi.row(this); header.addView(NotebookUi.text(this,"测试工具",26,NotebookUi.INK,true),NotebookUi.weight());
        Button back=NotebookUi.button(this,"返回笔记",false); back.setOnClickListener(v -> finish()); header.addView(back); page.addView(header); NotebookUi.gap(page,12);
        TextView hint=NotebookUi.text(this,"检查 Java、JNI 回调和 SO 执行。笔记数据与测试采样分别保存。",14,NotebookUi.MUTED,false); hint.setLineSpacing(NotebookUi.dp(this,5),1); page.addView(hint); NotebookUi.gap(page,20);
        page.addView(NotebookUi.text(this,"输入一段文字",14,NotebookUi.INK,true)); NotebookUi.gap(page,8);
        EditText input=new EditText(this); input.setId(R.id.check_input); input.setSingleLine(); input.setText("真机📱"); input.setTextSize(17); page.addView(input); NotebookUi.gap(page,14);
        Button run=NotebookUi.button(this,"运行一次校验",true); run.setId(R.id.run_checks); page.addView(run,NotebookUi.full()); NotebookUi.gap(page,12);
        Button sampling=NotebookUi.button(this,"",false); sampling.setId(R.id.toggle_sampling); page.addView(sampling,NotebookUi.full());
        TextView status=NotebookUi.text(this,"",12,NotebookUi.MUTED,false); status.setId(R.id.sampling_state); NotebookUi.gap(page,8); page.addView(status);
        Runnable showSampling=() -> {
            boolean enabled=getSharedPreferences("notebook-settings",Context.MODE_PRIVATE).getBoolean("sampling",true);
            sampling.setText(enabled?"暂停持续采样":"开启持续采样"); status.setText(enabled?"持续采样已开启 · 前台每 500 ms 调用一次":"持续采样已暂停 · 可以继续手动校验");
        };
        sampling.setOnClickListener(v -> {
            boolean enabled=getSharedPreferences("notebook-settings",Context.MODE_PRIVATE).getBoolean("sampling",true);
            getSharedPreferences("notebook-settings",Context.MODE_PRIVATE).edit().putBoolean("sampling",!enabled).apply(); sampler.start(); showSampling.run();
        }); showSampling.run(); NotebookUi.gap(page,22);
        ScrollView scroll=new ScrollView(this); TextView result=NotebookUi.text(this,"点击上方按钮查看本次结果。",14,NotebookUi.INK,false);
        result.setId(R.id.check_result); result.setTextIsSelectable(true); result.setLineSpacing(NotebookUi.dp(this,6),1); scroll.addView(result); page.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        run.setOnClickListener(v -> {
            try {
                JSONObject measured=FixtureSampler.capture(this); String roundTrip=Fixture.nativeRoundTrip(input.getText().toString());
                result.setText("本次校验\n\nJava 方法："+measured.getInt("java")+"\nNative 加法："+measured.getInt("native")+"\n循环计算："+measured.getInt("trace_result")
                    +"\nJNI → Java 回调："+roundTrip+"\n\n进程 PID："+measured.getInt("pid")+"\n包名："+getPackageName()+"\n\n预期：42 / 42 / 45\n启动校验："
                    +(FixtureApplication.report.startsWith("FIXTURE_FAILED")?FixtureApplication.report:"已完成"));
            } catch (Throwable error) { result.setText("校验失败\n"+error); }
        });
        page.setFocusableInTouchMode(true); page.requestFocus();
    }
    @Override protected void onResume() { super.onResume(); sampler.start(); }
    @Override protected void onPause() { sampler.stop(); super.onPause(); }
}
