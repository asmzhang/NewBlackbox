package top.niunaijun.blackboxa.view.analysis;

import android.app.Activity;
import android.content.pm.ApplicationInfo;
import android.content.Intent;
import android.database.Cursor;
import android.provider.OpenableColumns;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Parcel;
import android.view.Gravity;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import java.io.File;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;
import top.niunaijun.blackbox.BlackBoxCore;
import top.niunaijun.blackbox.core.env.BEnvironment;
import top.niunaijun.blackbox.fake.frameworks.BActivityManager;
import top.niunaijun.blackboxa.BuildConfig;

/** Minimal phone client of the same target-owned core used by the standard Frida adapter. */
public final class AnalysisActivity extends Activity {
    private static final String DESCRIPTOR = "dev.nativeengine.ResidentRuntime";
    /** Same ceiling the resident profile delivery uses; keeps one bound everywhere. */
    private static final int MAX_DELIVERED_SCRIPT_BYTES = 49152;
    private static final int INK = 0xff23322c, GREEN = 0xff246b58, MUTED = 0xff6d766d;
    private final ExecutorService worker = Executors.newSingleThreadExecutor(r -> { Thread t = new Thread(r,"analysis-phone-client"); t.setDaemon(true); return t; });
    private final Handler ui = new Handler();
    private final List<String> packages = new ArrayList<>();
    private Spinner targets, observationKind, observationWindow, nativeModules;
    private Spinner workspaceMode, userScripts, scriptPresets, localScripts;
    private EditText scriptName, scriptSource;
    private final List<String> localScriptNames = new ArrayList<>();
    // Built-in generic Frida templates for quick-fill; no business package/class/SO names.
    private static final String[] PRESET_NAMES = {"日志心跳", "Java 观察骨架", "Native 导出枚举"};
    private static final String[] PRESET_SOURCES = {
        "'use strict';\n// Logs a heartbeat from the target process; replace nothing.\nsetInterval(function () {\n  send({ event: 'heartbeat', pid: Process.id, ts: Date.now() });\n}, 1000);\nconsole.log('heartbeat preset ready pid=' + Process.id);\n",
        "'use strict';\n// Replace CLASS_NAME / METHOD_NAME with your target before loading.\nJava.perform(function () {\n  const C = Java.use('CLASS_NAME');\n  const m = C.METHOD_NAME.overload();\n  m.implementation = function () {\n    send({ event: 'java-enter', method: 'METHOD_NAME' });\n    const r = m.call(this);\n    send({ event: 'java-leave', method: 'METHOD_NAME' });\n    return r;\n  };\n  console.log('java observe preset ready');\n});\n",
        "'use strict';\n// Replace MODULE_NAME and optionally SYMBOL_NAME for your target.\nconst mods = Process.enumerateModules().filter(function (m) { return m.name === 'MODULE_NAME'; });\nif (mods.length !== 1) { console.log('expected exactly one MODULE_NAME mapping, got ' + mods.length); } else {\n  const exports = mods[0].enumerateExports().filter(function (e) { return e.type === 'function'; });\n  send({ event: 'native-exports', module: mods[0].name, count: exports.length, names: exports.slice(0, 32).map(function (e) { return e.name; }) });\n}\n"
    };
    private final List<String> scriptTasks = new ArrayList<>();
    private EditText className, method, arguments, returnType, moduleFilter, nativeSymbols, traceSymbol, traceBlocks, traceSamples, traceMillis;
    private final List<JSONObject> moduleInstances = new ArrayList<>();
    private TextView status, details;
    private LinearLayout rootPage;
    private volatile String selected;
    private volatile int knownPid;
    /**
     * Delivery state. The target spinner restores the per-package draft
     * asynchronously, so anything shown before it fires is lost. A delivery bumps
     * the stamp, and whichever side runs last applies it once.
     */
    private String deliveredName, deliveredSource, deliveredError;
    private long deliveryStamp, appliedStamp;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!BuildConfig.DEBUG || !BuildConfig.NATIVE_ENGINE_CONTROL || !BuildConfig.NATIVE_ENGINE_STANDARD) { finish(); return; }
        getWindow().setStatusBarColor(0xfff7f5ef); getWindow().setNavigationBarColor(0xfff7f5ef);
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        getWindow().setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN | android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        LinearLayout page = column(); page.setPadding(dp(20),dp(18),dp(20),dp(14)); page.setBackgroundColor(0xfff7f5ef);
        // The page is taller than a short screen (the observation form alone needs
        // ~1000px), and with SOFT_INPUT_ADJUST_RESIZE a raised IME shrinks the window
        // further, clipping every widget below the focused editor out of reach. Wrap it
        // in a ScrollView so those controls stay scrollable on any display.
        ScrollView scroller = new ScrollView(this); scroller.setFillViewport(true); scroller.setBackgroundColor(0xfff7f5ef);
        scroller.addView(page, new ScrollView.LayoutParams(-1, -2)); setContentView(scroller);
        rootPage=page; page.setFocusableInTouchMode(true);
        LinearLayout header = row(); header.addView(text("分析会话",26,INK,true),new LinearLayout.LayoutParams(0,-2,1));
        Button back=button("返回",false); back.setOnClickListener(v -> finish()); header.addView(back); page.addView(header); gap(page,10);
        page.addView(text("手机独立运行，PC 可接管同一会话。",13,MUTED,false)); gap(page,16);
        page.addView(text("目标 · User 0 · 主进程",12,MUTED,false));
        targets=new Spinner(this); targets.setContentDescription("选择目标应用"); page.addView(targets,new LinearLayout.LayoutParams(-1,dp(48)));
        LinearLayout launch=row();
        Button enable=button("启用并启动目标",true); enable.setContentDescription("启用并启动目标"); launch.addView(enable,new LinearLayout.LayoutParams(0,-2,1));
        Button open=button("打开目标",false); open.setContentDescription("打开分析目标"); launch.addView(open,new LinearLayout.LayoutParams(0,-2,1)); page.addView(launch); gap(page,12);
        status=text("尚未连接",14,INK,false); status.setContentDescription("会话状态"); page.addView(status); gap(page,10);
        LinearLayout control=row(); Button refresh=button("刷新",false), takeover=button("接回手机控制",false);
        refresh.setContentDescription("刷新分析会话"); takeover.setContentDescription("接回手机控制");
        control.addView(refresh,new LinearLayout.LayoutParams(0,-2,1)); control.addView(takeover,new LinearLayout.LayoutParams(0,-2,1)); page.addView(control); gap(page,16);
        workspaceMode=new Spinner(this);workspaceMode.setContentDescription("选择工作区");
        workspaceMode.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"JS 脚本","观察预设"}));page.addView(workspaceMode,new LinearLayout.LayoutParams(-1,dp(44)));gap(page,10);
        LinearLayout scriptForm=column(), presetForm=column();page.addView(scriptForm);page.addView(presetForm);
        scriptName=field("脚本文件名", "analysis_script_name");scriptForm.addView(scriptName);
        scriptSource=field("直接编写 Frida JavaScript", "analysis_script_source");scriptSource.setSingleLine(false);scriptSource.setGravity(Gravity.TOP|Gravity.LEFT);
        scriptSource.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE|android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        scriptSource.setTypeface(Typeface.MONOSPACE);
        // The editor is tall (a script is read, not peeked at: 118dp showed five
        // lines and scrolled off the top), so it is added *after* the pickers and
        // the action row. Otherwise 加载 sits below the fold and filling a preset
        // means scrolling past 220dp of code to find the button that runs it.
        scriptForm.addView(text("预设模板",12,MUTED,false));gap(scriptForm,4);
        LinearLayout presetRow=row();
        scriptPresets=new Spinner(this);scriptPresets.setContentDescription("选择脚本预设");
        scriptPresets.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,PRESET_NAMES));
        presetRow.addView(scriptPresets,new LinearLayout.LayoutParams(0,dp(44),1));
        Button applyPreset=button("填入",false);applyPreset.setContentDescription("填入脚本预设");
        presetRow.addView(applyPreset,new LinearLayout.LayoutParams(dp(80),dp(44)));
        scriptForm.addView(presetRow);gap(scriptForm,10);
        // Scripts already on the device (files/scripts/*.js): imported with no
        // keyboard and no system file picker.
        scriptForm.addView(text("本地脚本 · files/scripts",12,MUTED,false));gap(scriptForm,4);
        LinearLayout localRow=row();
        localScripts=new Spinner(this);localScripts.setContentDescription("选择本地脚本");
        localRow.addView(localScripts,new LinearLayout.LayoutParams(0,dp(44),1));
        Button refreshLocal=button("刷新",false);refreshLocal.setContentDescription("刷新本地脚本");
        Button importLocal=button("导入",false);importLocal.setContentDescription("导入本地脚本");
        localRow.addView(refreshLocal,new LinearLayout.LayoutParams(dp(72),dp(44)));
        localRow.addView(importLocal,new LinearLayout.LayoutParams(dp(72),dp(44)));
        scriptForm.addView(localRow);gap(scriptForm,12);
        // Primary actions. Only 加载 is filled: four green blocks in a row read as
        // one big button and hide which action actually runs the script.
        LinearLayout scriptActions=row();Button importScript=button("导入 JS",false),loadScript=button("加载",true),unloadScript=button("卸载",false),showLogs=button("日志",false);
        importScript.setContentDescription("导入 JS 文件");loadScript.setContentDescription("加载 JS 脚本");unloadScript.setContentDescription("卸载 JS 脚本");showLogs.setContentDescription("查看脚本日志");
        for(Button action:new Button[]{importScript,loadScript,unloadScript,showLogs})scriptActions.addView(action,new LinearLayout.LayoutParams(0,dp(46),1));scriptForm.addView(scriptActions);gap(scriptForm,10);
        scriptForm.addView(text("脚本内容",12,MUTED,false));gap(scriptForm,4);
        // 150dp is the ceiling that still leaves the details console on screen:
        // at 220dp the console collapsed to zero height and the import/compile
        // feedback became unreachable even by scrolling.
        scriptForm.addView(scriptSource,new LinearLayout.LayoutParams(-1,dp(150)));gap(scriptForm,12);
        applyPreset.setOnClickListener(v -> {int i=scriptPresets.getSelectedItemPosition();if(i<0||i>=PRESET_NAMES.length)return;
            scriptName.setText(PRESET_NAMES[i]+".js");scriptSource.setText(PRESET_SOURCES[i]);saveScriptDraft();status.setText("已填入："+PRESET_NAMES[i]);});
        refreshLocal.setOnClickListener(v -> refreshLocalScripts(true));
        importLocal.setOnClickListener(v -> {int i=localScripts.getSelectedItemPosition();
            if(i<0||i>=localScriptNames.size()){status.setText("先刷新本地脚本");return;}
            String name=localScriptNames.get(i);
            run(() -> {String source=readLocalScript(name);ui.post(() -> {if(isDestroyed())return;
                scriptName.setText(name);scriptSource.setText(source);saveScriptDraft();});
                return "已导入："+name+"\nUTF-8 字节："+source.getBytes(StandardCharsets.UTF_8).length+"\n点击加载执行。";});});
        userScripts=new Spinner(this);userScripts.setContentDescription("选择已加载脚本");scriptForm.addView(userScripts,new LinearLayout.LayoutParams(-1,dp(44)));
        importScript.setOnClickListener(v -> {hideKeyboard();Intent intent=new Intent(Intent.ACTION_OPEN_DOCUMENT);intent.setType("*/*");intent.addCategory(Intent.CATEGORY_OPENABLE);startActivityForResult(intent,1601);});
        loadScript.setOnClickListener(v -> loadScript(scriptName.getText().toString().trim(),scriptSource.getText().toString()));
        unloadScript.setOnClickListener(v -> {String id=selectedScript();if(id==null){status.setText("先刷新并选择脚本");return;}run(() -> {JSONObject task=(JSONObject)request("task.stop",new JSONObject().put("task_id",id));updateScripts(call("snapshot",new JSONObject()),id);return "已卸载："+id+"\n状态："+task.getString("state")+"\n任意脚本自行管理的副作用不会自动回滚。";});});
        showLogs.setOnClickListener(v -> showScriptLogs());
        workspaceMode.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener(){public void onItemSelected(android.widget.AdapterView<?> p,View v,int position,long id){scriptForm.setVisibility(position==0?View.VISIBLE:View.GONE);presetForm.setVisibility(position==1?View.VISIBLE:View.GONE);}public void onNothingSelected(android.widget.AdapterView<?> p){}});
        presetForm.setVisibility(View.GONE);
        presetForm.addView(text("观察任务",16,INK,true));
        observationKind=new Spinner(this); observationKind.setContentDescription("选择观察类型");
        observationKind.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"Java 方法","Native 函数","Native Trace"}));
        LinearLayout observationOptions=row(); observationOptions.addView(observationKind,new LinearLayout.LayoutParams(0,dp(44),1));
        observationWindow=new Spinner(this);observationWindow.setContentDescription("选择观察窗口");
        observationWindow.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"60 秒","5 分钟"}));
        observationOptions.addView(observationWindow,new LinearLayout.LayoutParams(dp(146),dp(44)));presetForm.addView(observationOptions);
        LinearLayout javaForm=column(), nativeForm=column();
        className=field("完整类名", "analysis_class"); method=field("方法名", "analysis_method"); arguments=field("参数类型 JSON 数组", "analysis_arguments"); returnType=field("返回类型，绑定 SO 用", "analysis_return_type");
        javaForm.addView(className); javaForm.addView(method); javaForm.addView(arguments); javaForm.addView(returnType);
        Button bindNative=button("绑定 SO",false);bindNative.setContentDescription("解析 native 方法到 SO 实例");javaForm.addView(bindNative);presetForm.addView(javaForm);
        moduleFilter=field("SO 名称筛选，刷新后生效", "analysis_native_module"); nativeForm.addView(moduleFilter);
        LinearLayout modulesRow=row(); nativeModules=new Spinner(this); nativeModules.setContentDescription("选择 SO 实例");
        modulesRow.addView(nativeModules,new LinearLayout.LayoutParams(0,dp(44),1));
        Button modulesRefresh=button("刷新 SO",false); modulesRefresh.setContentDescription("刷新 SO 实例"); modulesRow.addView(modulesRefresh); nativeForm.addView(modulesRow);
        nativeSymbols=field("导出符号 JSON 数组", "analysis_native_symbols"); nativeForm.addView(nativeSymbols);
        traceSymbol=field("单个导出函数名", "analysis_trace_symbol"); nativeForm.addView(traceSymbol);
        LinearLayout traceLimits=row(); traceBlocks=field("块数 ≤8192", "analysis_trace_blocks"); traceSamples=field("样本 ≤128", "analysis_trace_samples"); traceMillis=field("毫秒 ≤500", "analysis_trace_ms");
        for(EditText field:new EditText[]{traceBlocks,traceSamples,traceMillis}){field.setInputType(android.text.InputType.TYPE_CLASS_NUMBER);traceLimits.addView(field,new LinearLayout.LayoutParams(0,-2,1));}
        nativeForm.addView(traceLimits); presetForm.addView(nativeForm); nativeForm.setVisibility(View.GONE);
        Button preview=button("样本预览",false);preview.setContentDescription("查看 Trace 样本");
        observationKind.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener() {
            public void onItemSelected(android.widget.AdapterView<?> parent,View view,int position,long id) {
                javaForm.setVisibility(position==0?View.VISIBLE:View.GONE); nativeForm.setVisibility(position>0?View.VISIBLE:View.GONE);
                nativeSymbols.setVisibility(position==1?View.VISIBLE:View.GONE);traceSymbol.setVisibility(position==2?View.VISIBLE:View.GONE);traceLimits.setVisibility(position==2?View.VISIBLE:View.GONE);preview.setVisibility(position==2?View.VISIBLE:View.GONE);
            }
            public void onNothingSelected(android.widget.AdapterView<?> parent) {}
        });
        modulesRefresh.setOnClickListener(v -> loadModules());
        bindNative.setOnClickListener(v -> {
            String cls=className.getText().toString().trim(), name=method.getText().toString().trim(), args=arguments.getText().toString().trim(), ret=returnType.getText().toString().trim();
            if (cls.isEmpty()||name.isEmpty()||ret.isEmpty()) { status.setText("请输入类名、方法名和返回类型"); return; }
            try {
                JSONArray argumentTypes=new JSONArray(args.isEmpty()?"[]":args);
                run(() -> {
                    JSONObject binding=(JSONObject)request("java",new JSONObject().put("operation","native_bindings")
                        .put("params",new JSONObject().put("class_name",cls).put("method",name)
                            .put("argument_types",argumentTypes).put("return_type",ret)));
                    return formatBinding(binding);
                });
            } catch (Exception error) { status.setText("参数类型 JSON 无效"); }
        });
        LinearLayout tasks=row(); Button start=button("开始观察",true), stop=button("停止观察",false);
        start.setContentDescription("开始观察"); stop.setContentDescription("停止观察");
        tasks.addView(start,new LinearLayout.LayoutParams(0,-2,1)); tasks.addView(stop,new LinearLayout.LayoutParams(0,-2,1)); tasks.addView(preview,new LinearLayout.LayoutParams(0,-2,1));preview.setVisibility(View.GONE);presetForm.addView(tasks); gap(page,12);
        ScrollView scroll=new ScrollView(this); details=text("先选择目标并启用。默认观察 60 秒，可选 5 分钟。",12,MUTED,false); details.setContentDescription("分析会话详情"); details.setTextIsSelectable(true); scroll.addView(details);
        page.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
        List<ApplicationInfo> apps=BlackBoxCore.get().getInstalledApplications(0,0); List<String> labels=new ArrayList<>();
        String previous=getPreferences(MODE_PRIVATE).getString("package", ""); int chosen=0;
        for (ApplicationInfo app:apps) {
            packages.add(app.packageName); labels.add(app.loadLabel(getPackageManager())+" · "+app.packageName);
            if (app.packageName.equals(previous)) chosen=packages.size()-1;
        }
        targets.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,labels)); targets.setSelection(chosen);
        targets.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener() {
            public void onItemSelected(android.widget.AdapterView<?> parent,View view,int position,long id) {
                saveScriptDraft();selected=packages.get(position); knownPid=0; getPreferences(MODE_PRIVATE).edit().putString("package",selected).apply();
                scriptName.setText(getPreferences(MODE_PRIVATE).getString(selected+".script_name","script.js"));
                scriptSource.setText(getPreferences(MODE_PRIVATE).getString(selected+".script_source","console.log('script loaded; pid=' + Process.id);\n"));
                scriptTasks.clear();userScripts.setAdapter(new ArrayAdapter<>(AnalysisActivity.this,android.R.layout.simple_spinner_dropdown_item,new String[]{"刷新查看脚本"}));
                className.setText(getPreferences(MODE_PRIVATE).getString(selected+".class","")); method.setText(getPreferences(MODE_PRIVATE).getString(selected+".method",""));
                arguments.setText(getPreferences(MODE_PRIVATE).getString(selected+".arguments","[]")); returnType.setText(getPreferences(MODE_PRIVATE).getString(selected+".return_type","int")); status.setText("已选择目标，点击刷新或启用");
                applyDelivery();
                moduleFilter.setText(getPreferences(MODE_PRIVATE).getString(selected+".native_module",""));
                nativeSymbols.setText(getPreferences(MODE_PRIVATE).getString(selected+".native_symbols","[]"));
                traceSymbol.setText(getPreferences(MODE_PRIVATE).getString(selected+".trace_symbol",""));
                traceBlocks.setText(getPreferences(MODE_PRIVATE).getString(selected+".trace_blocks","2048"));
                traceSamples.setText(getPreferences(MODE_PRIVATE).getString(selected+".trace_samples","32"));
                traceMillis.setText(getPreferences(MODE_PRIVATE).getString(selected+".trace_ms","100"));
                moduleInstances.clear(); nativeModules.setAdapter(new ArrayAdapter<>(AnalysisActivity.this,android.R.layout.simple_spinner_dropdown_item,new String[]{"先刷新 SO 列表"}));
            }
            public void onNothingSelected(android.widget.AdapterView<?> parent) { selected=null; }
        });
        refreshLocalScripts(false);
        enable.setOnClickListener(v -> run(() -> {
            String pkg=target(); File directory=BEnvironment.getDataFilesDir(pkg,0); directory.mkdirs();
            JSONObject config=new JSONObject().put("package",pkg).put("process",pkg).put("enabled",true);
            File temporary=new File(directory,"nativeengine-resident.json.tmp"); Files.write(temporary.toPath(),config.toString().getBytes(StandardCharsets.UTF_8));
            Files.move(temporary.toPath(),new File(directory,"nativeengine-resident.json").toPath(),StandardCopyOption.REPLACE_EXISTING);
            BlackBoxCore.get().launchApk(pkg,0); return "已保存启动配置并打开目标。返回此页后点击刷新。";
        }));
        open.setOnClickListener(v -> run(() -> BlackBoxCore.get().launchApk(target(),0)?"目标已打开":"无法启动目标"));
        refresh.setOnClickListener(v -> refresh());
        takeover.setOnClickListener(v -> run(() -> { JSONObject snapshot=call("snapshot",new JSONObject()); return display(call("takeover",new JSONObject().put("generation",snapshot.getLong("control_generation")))); }));
        start.setOnClickListener(v -> {
            int duration=observationWindow.getSelectedItemPosition()==1?300000:60000;
            if (observationKind.getSelectedItemPosition()>0) {
                int position=nativeModules.getSelectedItemPosition();
                if(position<0||position>=moduleInstances.size()){status.setText("先刷新并选择 SO 实例");return;}
                JSONObject module=moduleInstances.get(position); String symbols=nativeSymbols.getText().toString();
                if(observationKind.getSelectedItemPosition()==2){
                    String symbol=traceSymbol.getText().toString().trim(),blocks=traceBlocks.getText().toString(),samples=traceSamples.getText().toString(),millis=traceMillis.getText().toString();
                    if(symbol.isEmpty()){status.setText("请输入一个导出函数名");return;}
                    getPreferences(MODE_PRIVATE).edit().putString(selected+".native_module",moduleFilter.getText().toString().trim()).putString(selected+".trace_symbol",symbol).putString(selected+".trace_blocks",blocks).putString(selected+".trace_samples",samples).putString(selected+".trace_ms",millis).apply();
                    run(() -> {request("task.start",new JSONObject().put("kind","native.trace").put("instance_id",module.getString("instance_id")).put("symbol",symbol).put("duration_ms",duration).put("max_blocks",Integer.parseInt(blocks)).put("max_samples",Integer.parseInt(samples)).put("max_ms",Integer.parseInt(millis)));return display(call("snapshot",new JSONObject()));});
                    return;
                }
                getPreferences(MODE_PRIVATE).edit().putString(selected+".native_module",moduleFilter.getText().toString().trim()).putString(selected+".native_symbols",symbols).apply();
                run(() -> { request("task.start",new JSONObject().put("kind","native.observe").put("instance_id",module.getString("instance_id")).put("symbols",new JSONArray(symbols)).put("duration_ms",duration));return display(call("snapshot",new JSONObject())); });
                return;
            }
            String cls=className.getText().toString().trim(), name=method.getText().toString().trim(), args=arguments.getText().toString();
            if (cls.isEmpty()||name.isEmpty()) { status.setText("请输入类名和方法名"); return; }
            getPreferences(MODE_PRIVATE).edit().putString(selected+".class",cls).putString(selected+".method",name).putString(selected+".arguments",args).apply();
            run(() -> { request("task.start",new JSONObject().put("kind","java.observe").put("class_name",cls).put("method",name).put("argument_types",new JSONArray(args)).put("duration_ms",duration)); return display(call("snapshot",new JSONObject())); });
        });
        stop.setOnClickListener(v -> {String kind=observationKind.getSelectedItemPosition()==2?"native.trace":observationKind.getSelectedItemPosition()==1?"native.observe":"java.observe";run(() -> {
            JSONObject snapshot=call("snapshot",new JSONObject());
            if (!"phone".equals(snapshot.getString("controller"))) snapshot=call("takeover",new JSONObject().put("generation",snapshot.getLong("control_generation")));
            JSONArray list=snapshot.getJSONArray("tasks");
            for (int i=0;i<list.length();i++) { JSONObject task=list.getJSONObject(i); if (kind.equals(task.optString("kind"))&&task.optInt("script_id")>0) request("task.stop",new JSONObject().put("task_id",task.getString("task_id"))); }
            return display(call("snapshot",new JSONObject()));
        });});
        preview.setOnClickListener(v -> run(() -> {
            JSONArray list=call("snapshot",new JSONObject()).getJSONArray("tasks");
            for(int i=list.length()-1;i>=0;i--){JSONObject task=list.getJSONObject(i);if(!"native.trace".equals(task.optString("kind")))continue;
                JSONObject trace=(JSONObject)request("task.trace",new JSONObject().put("task_id",task.getString("task_id")).put("limit",8));
                JSONObject stopped=trace.getJSONObject("events").optJSONObject("scoped-trace-stopped");if(stopped==null)continue;
                StringBuilder text=new StringBuilder("Trace 样本预览 · 前 8 条\n任务：").append(task.getString("task_id")).append("\n记录样本总数：").append(trace.getInt("total_samples"));
                JSONArray samples=stopped.getJSONArray("samples");for(int j=0;j<samples.length();j++){JSONObject sample=samples.getJSONObject(j);text.append("\n").append(sample.getString("start_offset")).append(" → ").append(sample.getString("end_offset"));}
                return text.toString();
            }return "尚无 Trace 结果。打开目标触发选定函数，再刷新。";
        }));
        acceptDeliveredScript(getIntent());
    }
    /** The one load path: the 加载 button and the external-file entry both use it. */
    private void loadScript(String name,String source){
        saveScriptDraft();
        run(() -> {JSONObject task=(JSONObject)request("task.start",new JSONObject().put("kind","script").put("name",name).put("source",source));String id=task.getString("task_id");updateScripts(call("snapshot",new JSONObject()),id);return "已加载："+name+"\n任务："+id+"\n点击日志查看 send / console / error。";});
    }
    @Override protected void onNewIntent(Intent intent){super.onNewIntent(intent);setIntent(intent);acceptDeliveredScript(intent);}
    /**
     * PC-free delivery: a file manager (or any app) hands us a .js via
     * ACTION_VIEW / ACTION_SEND. This is the only entry that needs neither a PC
     * nor a keyboard, which is what makes the phone usable on its own.
     *
     * Same limits as 本地脚本: {@code MAX_DELIVERED_SCRIPT_BYTES}, strict UTF-8,
     * no NUL. A rejected file says why in the status line instead of loading
     * part of it — a half-decoded script would hook the wrong strings.
     */
    private void acceptDeliveredScript(Intent intent){
        if(intent==null)return;
        String action=intent.getAction();
        boolean send=Intent.ACTION_SEND.equals(action);
        if(!Intent.ACTION_VIEW.equals(action)&&!send)return;
        Uri uri=intent.getData();
        if(uri==null&&send)uri=intent.getParcelableExtra(Intent.EXTRA_STREAM);
        String text=uri==null&&send?intent.getStringExtra(Intent.EXTRA_TEXT):null;
        // logcat is the only place a delivery failure is visible when the activity
        // is opened cold and the status line is scrolled out of view.
        android.util.Log.i("AnalysisDelivery","action="+action+" data="+uri+" text="+(text==null?"null":text.length()+"B"));
        if(uri==null&&text==null)return;
        String name=uri!=null&&uri.getLastPathSegment()!=null?uri.getLastPathSegment():"外部脚本.js";
        try{
            String source=uri!=null?readDeliveredUri(uri):decodeDeliveredText(text,name);
            // The target spinner restores the per-package draft asynchronously and
            // would overwrite anything shown here, so the delivery is stamped and
            // applyDelivery() re-asserts it if that restore lands afterwards.
            deliveredName=name;deliveredSource=source;deliveredError=null;deliveryStamp++;
            scriptName.setText(name);scriptSource.setText(source);
            status.setText(selected==null
                    ? "已接收外部脚本："+name+"（先选择目标再点加载）"
                    : "已接收外部脚本："+name+"（点『加载』执行）");
        }catch(Exception error){
            deliveredName=null;deliveredSource=null;deliveredError=String.valueOf(error.getMessage());deliveryStamp++;
            // The reason belongs in the status line: details sits below the fold, and
            // "not loaded" without a reason is indistinguishable from a UI glitch.
            status.setText("外部脚本未加载："+headline(deliveredError,40,"看下方详情"));
            details.setText(deliveredError);
        }
    }
    /** Re-assert the last delivery after the draft restore, and only once. */
    private void applyDelivery(){
        if(deliveryStamp==0||deliveryStamp==appliedStamp)return;
        appliedStamp=deliveryStamp;
        if(deliveredError!=null){status.setText("外部脚本未加载："+headline(deliveredError,40,"看下方详情"));details.setText(deliveredError);return;}
        if(deliveredSource==null)return;
        // Delivery fills the editor; it never runs the script. Opening a file is
        // not a request to hook whichever target happens to be selected first.
        scriptName.setText(deliveredName);scriptSource.setText(deliveredSource);
        status.setText("已接收外部脚本："+deliveredName+"（点『加载』执行）");
    }
    private String readDeliveredUri(Uri uri) throws Exception{
        byte[] buffer=new byte[MAX_DELIVERED_SCRIPT_BYTES+1];
        int length=0;
        try(InputStream in=getContentResolver().openInputStream(uri)){
            if(in==null)throw new IllegalArgumentException("无法读取："+uri);
            int read;
            while(length<buffer.length&&(read=in.read(buffer,length,buffer.length-length))>0)length+=read;
        }
        if(length>MAX_DELIVERED_SCRIPT_BYTES)
            throw new IllegalArgumentException("脚本超过 "+(MAX_DELIVERED_SCRIPT_BYTES/1024)+" KiB");
        byte[] bytes=new byte[length];
        System.arraycopy(buffer,0,bytes,0,length);
        return decodeStrictUtf8(bytes,uri.getLastPathSegment());
    }
    private String decodeDeliveredText(String text,String name) throws Exception{
        return decodeStrictUtf8(text.getBytes(StandardCharsets.UTF_8),name);
    }
    /** Strict UTF-8: a mojibake script would hook the wrong strings, so refuse it. */
    private String decodeStrictUtf8(byte[] bytes,String name) throws Exception{
        java.nio.charset.CharsetDecoder decoder=StandardCharsets.UTF_8.newDecoder()
            .onMalformedInput(java.nio.charset.CodingErrorAction.REPORT)
            .onUnmappableCharacter(java.nio.charset.CodingErrorAction.REPORT);
        String source=decoder.decode(java.nio.ByteBuffer.wrap(bytes)).toString();
        if(source.isEmpty())throw new IllegalArgumentException("脚本为空："+name);
        if(source.indexOf(0)>=0)throw new IllegalArgumentException("脚本包含 NUL："+name);
        return source;
    }
    private void saveScriptDraft(){if(selected!=null&&scriptSource!=null)getPreferences(MODE_PRIVATE).edit().putString(selected+".script_name",scriptName.getText().toString()).putString(selected+".script_source",scriptSource.getText().toString()).apply();}
    /** Directory scanned by the "本地脚本" row: <files>/scripts/*.js, no storage permission needed. */
    private File localScriptDir(){File dir=new File(getFilesDir(),"scripts");if(!dir.isDirectory())dir.mkdirs();return dir;}
    private void refreshLocalScripts(boolean announce){
        File[] files=localScriptDir().listFiles((dir,name) -> name.endsWith(".js"));
        localScriptNames.clear();
        if(files!=null){java.util.Arrays.sort(files,java.util.Comparator.comparing(File::getName));for(File file:files)localScriptNames.add(file.getName());}
        if(localScripts!=null)localScripts.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,localScriptNames));
        if(announce)status.setText("本地脚本："+localScriptNames.size()+" 个");
    }
    private String readLocalScript(String name) throws Exception {
        File file=new File(localScriptDir(),name);
        if(!file.isFile())throw new IllegalArgumentException("脚本不存在："+name);
        if(file.length()>MAX_DELIVERED_SCRIPT_BYTES)throw new IllegalArgumentException("脚本超过 "+(MAX_DELIVERED_SCRIPT_BYTES/1024)+" KiB");
        // Same strict decoder as external delivery: a lax one here silently
        // replaced bad bytes, so the phone accepted a script the resident
        // profile path would have rejected.
        return decodeStrictUtf8(Files.readAllBytes(file.toPath()),name);
    }
    private String selectedScript(){int index=userScripts.getSelectedItemPosition();return index>=0&&index<scriptTasks.size()?scriptTasks.get(index):null;}
    private void updateScripts(JSONObject state,String preferred) throws Exception {
        String pkg=target();List<String> ids=new ArrayList<>(),labels=new ArrayList<>();JSONArray tasks=state.getJSONArray("tasks");
        for(int i=tasks.length()-1;i>=0;i--){JSONObject task=tasks.getJSONObject(i);if(!"script".equals(task.optString("kind")))continue;ids.add(task.getString("task_id"));labels.add(task.getJSONObject("config").getString("name")+" · "+task.getString("state")+" · "+task.getString("task_id"));}
        ui.post(() -> {if(isDestroyed()||!pkg.equals(selected))return;scriptTasks.clear();scriptTasks.addAll(ids);userScripts.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,labels.isEmpty()?java.util.Collections.singletonList("尚无脚本"):labels));int chosen=ids.indexOf(preferred);if(chosen>=0)userScripts.setSelection(chosen);});
    }
    private void showScriptLogs() {
        String id = selectedScript();
        if (id == null) { status.setText("先刷新并选择脚本"); return; }
        run(() -> {
            JSONObject page = (JSONObject) request("task.logs", new JSONObject().put("task_id", id).put("limit", 16));
            StringBuilder content = new StringBuilder();
            long through = page.getLong("last_sequence");
            // One refresh reads the retained window. New events belong to the next refresh.
            while (true) {
                JSONArray events = page.getJSONArray("events");
                for (int i = 0; i < events.length(); i++) {
                    JSONObject event = events.getJSONObject(i);
                    if (event.getLong("sequence") > through) break;
                    JSONObject message = event.getJSONObject("message");
                    content.append("\n#").append(event.getLong("sequence")).append(" ");
                    String type = message.optString("type");
                    if (type.equals("log")) content.append(message.optString("level")).append(": ").append(message.optString("payload"));
                    else if (type.equals("error")) content.append(message.optString("stack", message.optString("description")));
                    else content.append(message.toString());
                    if (event.has("data_base64")) content.append("\n[data base64] ").append(event.getString("data_base64"));
                    if (event.optBoolean("truncated")) content.append(" [已截断]");
                    content.append("\n");
                }
                if (!page.getBoolean("has_more") || page.getLong("next_after") >= through) break;
                page = (JSONObject) request("task.logs", new JSONObject().put("task_id", id).put("after", page.getLong("next_after")).put("limit", 16));
            }
            String visible = content.length() > 16000 ? content.substring(content.length() - 16000) : content.toString();
            return "JS 日志 · " + id + "\n状态：" + page.getString("state") + "\n滚动丢弃：" + page.getInt("logs_dropped") + "\n" + visible;
        });
    }
    @Override protected void onActivityResult(int requestCode,int resultCode,Intent data){super.onActivityResult(requestCode,resultCode,data);if(requestCode!=1601||resultCode!=RESULT_OK||data==null||data.getData()==null)return;
        android.net.Uri uri=data.getData();String pkg=selected;run(() -> {java.io.ByteArrayOutputStream bytes=new java.io.ByteArrayOutputStream();try(java.io.InputStream input=getContentResolver().openInputStream(uri)){if(input==null)throw new IllegalArgumentException("无法读取脚本");byte[] buffer=new byte[4096];for(int count;(count=input.read(buffer))!=-1;){if(bytes.size()+count>49152)throw new IllegalArgumentException("脚本超过 48 KiB");bytes.write(buffer,0,count);}}
            String source=StandardCharsets.UTF_8.newDecoder().decode(java.nio.ByteBuffer.wrap(bytes.toByteArray())).toString();if(source.indexOf(0)>=0)throw new IllegalArgumentException("脚本包含 NUL");String name="script.js";try(Cursor cursor=getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)){if(cursor!=null&&cursor.moveToFirst())name=cursor.getString(0);}String filename=name;
            ui.post(() -> {if(!isDestroyed()&&pkg!=null&&pkg.equals(selected)){scriptName.setText(filename);scriptSource.setText(source);saveScriptDraft();}});return "已导入："+name+"\nUTF-8 字节："+bytes.size()+"\n点击加载执行。";});}
    private String formatBinding(JSONObject binding) throws Exception {
        JSONObject so=binding.optJSONObject("so_instance"), quick=binding.optJSONObject("quick_code"), declaration=binding.optJSONObject("declaration");
        StringBuilder text=new StringBuilder("Native 绑定");
        if(declaration!=null)text.append("\n方法：").append(declaration.optString("declaring_class","")).append(".").append(declaration.optString("name","")).append(declaration.optString("jni_descriptor",""));
        text.append("\n状态：").append(binding.optString("native_address_state")).append(" · 来源：").append(binding.optString("source")).append("（").append(binding.optString("source_confidence")).append("）");
        text.append("\njniCode：").append(binding.optString("jni_code"));
        if(so!=null){text.append("\nSO 实例：").append(so.optString("name")).append("\n路径：").append(so.optString("path")).append(" + 0x").append(Integer.toHexString(so.optInt("offset")));}
        text.append("\n符号名：").append(binding.optString("symbol_name", "无（不采用近似符号）"));
        if(quick!=null){text.append("\nquickCode：").append(quick.optString("address")).append(" · libart trampoline：").append(quick.optBoolean("is_art_trampoline"));
            JSONObject qm=quick.optJSONObject("module"); if(qm!=null)text.append("\nquickCode 模块：").append(qm.optString("path"));}
        return text.toString();
    }
    private void loadModules() {
        if(selected==null){status.setText("请先选择目标");return;}
        String pkg=target(), name=moduleFilter.getText().toString().trim();
        run(() -> {
            List<JSONObject> found=new ArrayList<>(); List<String> labels=new ArrayList<>(); int offset=0;
            do {
                JSONObject params=new JSONObject().put("offset",offset).put("limit",128); if(!name.isEmpty())params.put("name",name);
                JSONObject result=(JSONObject)request("modules",params); JSONArray rows=result.getJSONArray("instances");
                for(int i=0;i<rows.length();i++){JSONObject module=rows.getJSONObject(i);found.add(module);labels.add(module.getString("base")+" · "+module.getString("instance_id")+" · "+module.getString("name"));}
                offset=result.isNull("next_offset")?-1:result.getInt("next_offset");
            } while(offset>=0);
            ui.post(() -> {if(!isDestroyed()&&pkg.equals(selected)){moduleInstances.clear();moduleInstances.addAll(found);nativeModules.setAdapter(new ArrayAdapter<>(this,android.R.layout.simple_spinner_dropdown_item,labels.isEmpty()?java.util.Collections.singletonList("没有匹配的 SO"):labels));}});
            return "已找到 "+found.size()+" 个 SO 实例。选择后填写导出符号；实例失效时需要刷新。";
        });
    }
    private String target() { if(selected==null)throw new IllegalStateException("请先选择目标"); return selected; }
    private JSONObject call(String method,JSONObject params) throws Exception {
        if (knownPid>0) {
            File wchan=new File("/proc/"+knownPid+"/task/"+knownPid+"/wchan");
            if(wchan.isFile() && new String(Files.readAllBytes(wchan.toPath()),StandardCharsets.UTF_8).trim().equals("do_freezer_trap"))
                throw new IllegalStateException("目标被系统冻结，请先打开目标。未修改系统冻结设置。");
        }
        IBinder binder=BActivityManager.get().getService().getEngineController(target(),target(),0);
        if(binder==null)throw new IllegalStateException("目标尚未运行，请先启用并启动目标");
        Parcel data=Parcel.obtain(),reply=Parcel.obtain();
        try {
            data.writeInterfaceToken(DESCRIPTOR); data.writeString(method); data.writeString(params.toString());
            if(!binder.transact(IBinder.FIRST_CALL_TRANSACTION,data,reply,0))throw new IllegalStateException("目标不支持分析接口");
            reply.readException(); JSONObject result=new JSONObject(reply.readString());
            if(result.has("pid"))knownPid=result.getInt("pid"); return result;
        } finally { data.recycle(); reply.recycle(); }
    }
    private Object request(String method,JSONObject params) throws Exception {
        JSONObject current=call("snapshot",new JSONObject());
        String id=call("submit",new JSONObject().put("generation",current.getLong("control_generation")).put("method",method).put("params",params)).getString("request_id");
        long end=android.os.SystemClock.elapsedRealtime()+5000;
        while(android.os.SystemClock.elapsedRealtime()<end) {
            JSONObject result=call("response",new JSONObject().put("request_id",id));
            if(!"pending".equals(result.getString("state"))) {
                call("forget",new JSONObject().put("request_id",id));
                if(result.has("error"))throw new IllegalStateException(result.getString("error")); return result.opt("result");
            }
            Thread.sleep(30);
        }
        throw new IllegalStateException("等待超时，任务可能仍在执行；请刷新确认");
    }
    private String display(JSONObject snapshot) throws Exception {
        String state=snapshot.getString("status"), owner=snapshot.getString("controller");
        String heading="active".equals(state)?"phone".equals(owner)?"运行中 · 手机控制":"运行中 · PC 控制":"状态："+state;
        ui.post(() -> status.setText(heading));
        StringBuilder text=new StringBuilder("PID：").append(snapshot.getInt("pid")).append("\n会话：").append(snapshot.getString("runtime_id")).append("\n控制代次：").append(snapshot.getLong("control_generation"));
        JSONArray tasks=snapshot.getJSONArray("tasks");
        for(int i=0;i<tasks.length();i++){
            JSONObject task=tasks.getJSONObject(i);text.append("\n\n任务：").append(task.getString("task_id")).append("\n类型：").append(task.getString("kind")).append("\n状态：").append(task.getString("state")).append("\n收到事件：").append(task.getInt("received")).append("\n观察调用：").append(task.optInt("observed_calls"));
            if(task.optString("kind").startsWith("native.")){JSONObject config=task.getJSONObject("config");text.append("\nSO 实例：").append(config.optString("instance_id")).append("\nSO 引用：").append(task.optBoolean("binding_held")?"保留":"已释放");JSONArray symbols=config.optJSONArray("symbols");if(symbols!=null)for(int j=0;j<symbols.length();j++){JSONObject symbol=symbols.getJSONObject(j);text.append("\n").append(symbol.getString("name")).append(" · ").append(symbol.getString("base")).append("\n").append(symbol.getString("symbol")).append(" + ").append(symbol.getString("offset"));}}
            if(task.has("trace")){JSONObject trace=task.getJSONObject("trace");JSONObject stopped=trace.getJSONObject("events").optJSONObject("scoped-trace-stopped");text.append("\nTrace：").append(!trace.optBoolean("claimed")?trace.optBoolean("script_unloaded")?"未进入，已结束":"等待函数进入":trace.optBoolean("active")?"记录中":trace.optBoolean("returned")?"函数已返回":"记录停止，等待函数返回");if(stopped!=null)text.append("\n停止原因：").append(stopped.getString("reason")).append("\n目标块：").append(stopped.getInt("target_blocks")).append(" · 样本：").append(stopped.optInt("sample_count"));text.append("\n脚本卸载：").append(trace.optBoolean("script_unloaded")?"完成":"待完成");}
            if(task.has("error"))text.append("\n任务错误：").append(task.getString("error"));
        }
        text.append("\n\n丢弃事件：").append(snapshot.optLong("events_dropped"));
        if(snapshot.has("error")&&!snapshot.isNull("error"))text.append("\n错误：").append(snapshot.getString("error"));
        return text.toString();
    }
    private void refresh(){String chosen=selectedScript();run(() -> {JSONObject state=call("snapshot",new JSONObject());if("not_configured".equals(state.getString("status")))state=call("initialize",new JSONObject());updateScripts(state,chosen);return display(state);});}
    private interface Action{String run()throws Exception;}
    private void hideKeyboard(){View focus=getCurrentFocus();if(focus!=null)focus.clearFocus();rootPage.requestFocus();((android.view.inputmethod.InputMethodManager)getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(rootPage.getWindowToken(),0);}
    private void run(Action action){hideKeyboard();status.setText("正在处理…");worker.execute(() -> {try{String result=action.run();ui.post(() -> {if(!isDestroyed()){details.setText(result);if("正在处理…".contentEquals(status.getText()))status.setText(headline(result,48,"操作完成，可刷新查看状态"));}});}catch(Exception error){ui.post(() -> {if(!isDestroyed()){details.setText(String.valueOf(error.getMessage()));status.setText("操作未完成："+headline(String.valueOf(error.getMessage()),60,"看下方详情"));}});}});}
    /**
     * One-line summary for the status bar. The details console sits below the fold
     * on this page, so an outcome worth reading ("已导入：x.js", "SCRIPT_COMPILE: …")
     * must not live only there.
     */
    private static String headline(String result,int max,String fallback){
        if(result==null)return fallback;
        int newline=result.indexOf('\n');
        String first=(newline<0?result:result.substring(0,newline)).trim();
        if(first.isEmpty())return fallback;
        return first.length()<=max?first:first.substring(0,max)+"…";
    }
    private int dp(int n){return Math.round(getResources().getDisplayMetrics().density*n);}
    private LinearLayout column(){LinearLayout v=new LinearLayout(this);v.setOrientation(LinearLayout.VERTICAL);return v;}
    private LinearLayout row(){LinearLayout v=new LinearLayout(this);v.setGravity(Gravity.CENTER_VERTICAL);return v;}
    private TextView text(String label,int size,int color,boolean bold){TextView v=new TextView(this);v.setText(label);v.setTextSize(size);v.setTextColor(color);if(bold)v.setTypeface(null,Typeface.BOLD);return v;}
    private Button button(String label,boolean primary){Button v=new Button(this);v.setText(label);v.setAllCaps(false);v.setTextColor(primary?Color.WHITE:GREEN);v.setMinHeight(dp(44));GradientDrawable b=new GradientDrawable();b.setColor(primary?GREEN:Color.WHITE);b.setCornerRadius(dp(12));v.setBackground(b);v.setPadding(dp(8),dp(6),dp(8),dp(6));return v;}
    private EditText field(String hint,String tag){EditText v=new EditText(this);v.setHint(hint);v.setSingleLine();v.setTextSize(13);v.setContentDescription(tag);return v;}
    private void gap(LinearLayout parent,int n){parent.addView(new View(this),new LinearLayout.LayoutParams(1,dp(n)));}
    @Override protected void onResume(){super.onResume();if(rootPage!=null)hideKeyboard();}
    @Override protected void onPause(){saveScriptDraft();super.onPause();}
    @Override protected void onDestroy(){worker.shutdownNow();super.onDestroy();}
}
