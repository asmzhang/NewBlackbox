package dev.nativeengine.fixture;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public final class FixtureActivity extends Activity {
    private NoteRepository repository;
    private FixtureSampler sampler;
    private LinearLayout notes;
    private TextView count;
    private EditText search;
    private Button all, starred;
    private boolean starredOnly;
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        repository = new NoteRepository(this); sampler = new FixtureSampler(this);
        starredOnly = state != null && state.getBoolean("starred");
        LinearLayout page = NotebookUi.page(this), header = NotebookUi.row(this), heading = NotebookUi.column(this);
        heading.addView(NotebookUi.text(this,"纸页",32,NotebookUi.INK,true)); NotebookUi.gap(heading,7);
        heading.addView(NotebookUi.text(this,"把灵感，留在本机。",13,NotebookUi.MUTED,false)); header.addView(heading,NotebookUi.weight());
        Button create = NotebookUi.button(this,"+ 新建",true); create.setId(R.id.new_note); create.setOnClickListener(v -> open(-1)); header.addView(create);
        page.addView(header); NotebookUi.gap(page,24);
        search = new EditText(this); search.setId(R.id.note_search); search.setSingleLine(true); search.setTextSize(15); search.setHint("搜索标题或正文");
        search.setTextColor(NotebookUi.INK); search.setHintTextColor(NotebookUi.MUTED); search.setPadding(NotebookUi.dp(this,16),NotebookUi.dp(this,10),NotebookUi.dp(this,16),NotebookUi.dp(this,10));
        search.setBackground(NotebookUi.shape(Color.WHITE,NotebookUi.LINE,NotebookUi.dp(this,14))); page.addView(search,NotebookUi.full()); NotebookUi.gap(page,16);
        LinearLayout filters = NotebookUi.row(this); all = NotebookUi.button(this,"全部笔记",false); all.setId(R.id.filter_all);
        starred = NotebookUi.button(this,"已收藏",false); starred.setId(R.id.filter_starred);
        all.setOnClickListener(v -> { starredOnly=false; render(); }); starred.setOnClickListener(v -> { starredOnly=true; render(); });
        filters.addView(all); filters.addView(new View(this),new LinearLayout.LayoutParams(NotebookUi.dp(this,10),1)); filters.addView(starred);
        page.addView(filters); NotebookUi.gap(page,18); count=NotebookUi.text(this,"",12,NotebookUi.MUTED,false); page.addView(count); NotebookUi.gap(page,10);
        ScrollView scroll = new ScrollView(this); scroll.setFillViewport(true); scroll.setClipToPadding(false); notes=NotebookUi.column(this); scroll.addView(notes);
        page.addView(scroll,new LinearLayout.LayoutParams(-1,0,1)); NotebookUi.gap(page,10);
        LinearLayout footer = NotebookUi.row(this); footer.addView(NotebookUi.text(this,"离线保存 · 无需账号",11,NotebookUi.MUTED,false),NotebookUi.weight());
        Button tools = NotebookUi.button(this,"测试工具",false); tools.setId(R.id.open_tools); tools.setOnClickListener(v -> startActivity(new Intent(this,DiagnosticsActivity.class)));
        footer.addView(tools); page.addView(footer);
        search.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s,int start,int before,int after) {}
            public void onTextChanged(CharSequence s,int start,int before,int count) { render(); }
            public void afterTextChanged(Editable value) {}
        });
        if (state != null) search.setText(state.getString("query",""));
        page.setFocusableInTouchMode(true); page.requestFocus();
    }
    private void open(long id) { startActivity(new Intent(this,NoteEditorActivity.class).putExtra("note_id",id)); }
    private void render() {
        if (notes == null) return;
        List<NoteRepository.Note> found=repository.list(search.getText().toString(),starredOnly);
        all.setTextColor(starredOnly?NotebookUi.MUTED:NotebookUi.GREEN); starred.setTextColor(starredOnly?NotebookUi.GREEN:NotebookUi.MUTED);
        count.setText((starredOnly?"收藏":"全部")+" · "+found.size()+" 篇笔记"); notes.removeAllViews();
        if (found.isEmpty()) {
            LinearLayout empty=NotebookUi.column(this); empty.setGravity(Gravity.CENTER); empty.setPadding(0,NotebookUi.dp(this,72),0,0);
            empty.addView(NotebookUi.text(this,search.length()>0?"没有找到这段文字":"这里等你写下第一笔",19,NotebookUi.INK,true)); NotebookUi.gap(empty,12);
            empty.addView(NotebookUi.text(this,search.length()>0?"换个关键词试试。":"点右上角“新建”，记录一点今天。",13,NotebookUi.MUTED,false)); notes.addView(empty);
        }
        SimpleDateFormat date=new SimpleDateFormat("MM月dd日 HH:mm",Locale.CHINA);
        for (NoteRepository.Note note:found) {
            LinearLayout card=NotebookUi.column(this); card.setId(R.id.note_row); card.setContentDescription("打开笔记："+note.title);
            card.setPadding(NotebookUi.dp(this,17),NotebookUi.dp(this,17),NotebookUi.dp(this,15),NotebookUi.dp(this,15));
            card.setBackground(NotebookUi.shape(Color.WHITE,NotebookUi.LINE,NotebookUi.dp(this,18)));
            LinearLayout title=NotebookUi.row(this); TextView name=NotebookUi.text(this,note.title,18,NotebookUi.INK,true); name.setMaxLines(2); title.addView(name,NotebookUi.weight());
            TextView star=NotebookUi.text(this,note.starred?"★":"☆",26,note.starred?NotebookUi.GREEN:NotebookUi.MUTED,false); star.setId(R.id.note_star);
            star.setContentDescription((note.starred?"取消收藏：":"收藏笔记：")+note.title); star.setGravity(Gravity.CENTER); star.setMinWidth(NotebookUi.dp(this,44)); star.setMinHeight(NotebookUi.dp(this,44));
            star.setOnClickListener(v -> { repository.star(note.id,!note.starred); render(); }); title.addView(star); card.addView(title); NotebookUi.gap(card,5);
            TextView body=NotebookUi.text(this,note.body.trim().isEmpty()?"还没有正文":note.body.replace('\n',' '),14,NotebookUi.MUTED,false);
            body.setMaxLines(3); body.setLineSpacing(NotebookUi.dp(this,4),1); card.addView(body); NotebookUi.gap(card,17);
            card.addView(NotebookUi.text(this,date.format(new Date(note.updatedAt))+"   ·   "+note.body.length()+" 字",11,NotebookUi.MUTED,false));
            card.setOnClickListener(v -> open(note.id)); notes.addView(card,NotebookUi.full()); NotebookUi.gap(notes,12);
        }
    }
    @Override protected void onResume() { super.onResume(); render(); sampler.start(); }
    @Override protected void onPause() { sampler.stop(); super.onPause(); }
    @Override protected void onDestroy() { repository.close(); super.onDestroy(); }
    @Override protected void onSaveInstanceState(Bundle out) { out.putBoolean("starred",starredOnly); out.putString("query",search.getText().toString()); super.onSaveInstanceState(out); }
}
