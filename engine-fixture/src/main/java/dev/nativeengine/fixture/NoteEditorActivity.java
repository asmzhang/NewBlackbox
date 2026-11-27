package dev.nativeengine.fixture;

import android.app.Activity;
import android.app.AlertDialog;
import android.os.Bundle;
import android.text.InputFilter;
import android.view.Gravity;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

public final class NoteEditorActivity extends Activity {
    private NoteRepository repository;
    private EditText title,body;
    private long id;
    private boolean starred;
    private String originalTitle="",originalBody="";
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state); repository=new NoteRepository(this); id=getIntent().getLongExtra("note_id",-1);
        NoteRepository.Note note=id<0?null:repository.get(id);
        if (id>=0 && note==null) { Toast.makeText(this,"这篇笔记已不存在",Toast.LENGTH_SHORT).show(); finish(); return; }
        if (note!=null) { originalTitle=note.title; originalBody=note.body; starred=note.starred; }
        LinearLayout page=NotebookUi.page(this),bar=NotebookUi.row(this);
        Button back=NotebookUi.button(this,"‹ 返回",false); back.setId(R.id.editor_back); back.setOnClickListener(v -> onBackPressed()); bar.addView(back);
        TextView heading=NotebookUi.text(this,id<0?"新笔记":"编辑笔记",16,NotebookUi.INK,true); heading.setGravity(Gravity.CENTER); bar.addView(heading,NotebookUi.weight());
        Button save=NotebookUi.button(this,"保存",true); save.setId(R.id.save_note); save.setOnClickListener(v -> save()); bar.addView(save); page.addView(bar); NotebookUi.gap(page,26);
        title=new EditText(this); title.setId(R.id.editor_title); title.setHint("给这篇笔记起个名字"); title.setSingleLine(); title.setTextSize(23); title.setTextColor(NotebookUi.INK);
        title.setHintTextColor(NotebookUi.MUTED); title.setBackgroundColor(android.graphics.Color.TRANSPARENT); title.setFilters(new InputFilter[]{new InputFilter.LengthFilter(160)});
        page.addView(title,NotebookUi.full()); NotebookUi.gap(page,14);
        body=new EditText(this); body.setId(R.id.editor_body); body.setHint("从这里开始写……"); body.setTextSize(17); body.setTextColor(NotebookUi.INK); body.setHintTextColor(NotebookUi.MUTED);
        body.setGravity(Gravity.TOP); body.setLineSpacing(NotebookUi.dp(this,7),1); body.setBackgroundColor(android.graphics.Color.TRANSPARENT);
        body.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE|android.text.InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        body.setFilters(new InputFilter[]{new InputFilter.LengthFilter(20000)}); page.addView(body,new LinearLayout.LayoutParams(-1,0,1));
        title.setText(state==null?originalTitle:state.getString("draft_title",originalTitle)); body.setText(state==null?originalBody:state.getString("draft_body",originalBody));
        LinearLayout footer=NotebookUi.row(this); footer.addView(NotebookUi.text(this,"保存后保留在本机",12,NotebookUi.MUTED,false),NotebookUi.weight());
        if (id>=0) {
            Button delete=NotebookUi.button(this,"删除",false); delete.setId(R.id.delete_note);
            delete.setOnClickListener(v -> new AlertDialog.Builder(this).setTitle("删除这篇笔记？").setMessage("删除后无法恢复。")
                .setNegativeButton("取消",null).setPositiveButton("删除",(dialog,which) -> { repository.delete(id); finish(); }).show()); footer.addView(delete);
        }
        page.addView(footer); page.setFocusableInTouchMode(true); page.requestFocus();
    }
    private void save() {
        if (title.getText().toString().trim().isEmpty() && body.getText().toString().trim().isEmpty()) { Toast.makeText(this,"先写一点内容再保存",Toast.LENGTH_SHORT).show(); return; }
        try { repository.save(id,title.getText().toString(),body.getText().toString(),starred); finish(); }
        catch (Exception error) { Toast.makeText(this,error.getMessage(),Toast.LENGTH_LONG).show(); }
    }
    @Override public void onBackPressed() {
        if (title!=null && (!originalTitle.equals(title.getText().toString()) || !originalBody.equals(body.getText().toString()))) {
            new AlertDialog.Builder(this).setTitle("还没有保存").setMessage("要保留刚刚写下的内容吗？")
                .setPositiveButton("保存",(dialog,which) -> save()).setNegativeButton("放弃",(dialog,which) -> finish()).setNeutralButton("继续编辑",null).show();
        } else super.onBackPressed();
    }
    @Override protected void onSaveInstanceState(Bundle out) { if (title!=null) { out.putString("draft_title",title.getText().toString()); out.putString("draft_body",body.getText().toString()); } super.onSaveInstanceState(out); }
    @Override protected void onDestroy() { if (repository!=null) repository.close(); super.onDestroy(); }
}
