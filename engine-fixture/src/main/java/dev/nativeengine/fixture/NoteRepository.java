package dev.nativeengine.fixture;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import java.util.ArrayList;
import java.util.List;

/** Real local app data with stable IDs and parameterized SQLite operations. */
public final class NoteRepository extends SQLiteOpenHelper {
    public static final class Note {
        public final long id, updatedAt;
        public final String title, body;
        public final boolean starred;
        Note(long id, String title, String body, boolean starred, long updatedAt) {
            this.id = id; this.title = title; this.body = body; this.starred = starred; this.updatedAt = updatedAt;
        }
    }
    public NoteRepository(Context context) { super(context, "paper-notes.db", null, 1); }
    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE notes (_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, starred INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)");
        db.insertOrThrow("notes", null, values("欢迎来到纸页", "想法、待办，或一句刚刚想到的话。\n\n所有笔记保存在本机。点右上角“新建”，开始写下第一篇。", true));
    }
    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) { }
    private static ContentValues values(String title, String body, boolean starred) {
        if (title == null || body == null || title.length() > 160 || body.length() > 20000)
            throw new IllegalArgumentException("标题最多 160 字，正文最多 20000 字");
        ContentValues value = new ContentValues();
        value.put("title", title.trim().isEmpty() ? "未命名笔记" : title.trim());
        value.put("body", body); value.put("starred", starred ? 1 : 0); value.put("updated_at", System.currentTimeMillis());
        return value;
    }
    private static Note read(Cursor c) { return new Note(c.getLong(0), c.getString(1), c.getString(2), c.getInt(3) != 0, c.getLong(4)); }
    public List<Note> list(String query, boolean starredOnly) {
        String selection = starredOnly ? "starred = 1" : null;
        String[] arguments = null;
        if (query != null && !query.trim().isEmpty()) {
            selection = (selection == null ? "" : selection + " AND ") + "(instr(title, ?) > 0 OR instr(body, ?) > 0)";
            arguments = new String[]{query.trim(), query.trim()};
        }
        List<Note> notes = new ArrayList<>();
        try (Cursor c = getReadableDatabase().query("notes", null, selection, arguments, null, null, "updated_at DESC, _id DESC")) {
            while (c.moveToNext()) notes.add(read(c));
        }
        return notes;
    }
    public Note get(long id) {
        try (Cursor c = getReadableDatabase().query("notes", null, "_id = ?", new String[]{String.valueOf(id)}, null, null, null)) {
            return c.moveToFirst() ? read(c) : null;
        }
    }
    public long save(long id, String title, String body, boolean starred) {
        ContentValues value = values(title, body, starred);
        if (id < 0) return getWritableDatabase().insertOrThrow("notes", null, value);
        if (getWritableDatabase().update("notes", value, "_id = ?", new String[]{String.valueOf(id)}) != 1)
            throw new IllegalStateException("这篇笔记已被删除");
        return id;
    }
    public void star(long id, boolean starred) {
        ContentValues value = new ContentValues(); value.put("starred", starred ? 1 : 0);
        getWritableDatabase().update("notes", value, "_id = ?", new String[]{String.valueOf(id)});
    }
    public void delete(long id) { getWritableDatabase().delete("notes", "_id = ?", new String[]{String.valueOf(id)}); }
}
