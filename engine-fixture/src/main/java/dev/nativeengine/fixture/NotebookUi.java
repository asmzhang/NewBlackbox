package dev.nativeengine.fixture;

import android.app.Activity;
import android.content.Context;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

final class NotebookUi {
    static final int PAPER = Color.rgb(247,245,239), INK = Color.rgb(35,50,44), MUTED = Color.rgb(109,118,109), GREEN = Color.rgb(36,107,88), LINE = Color.rgb(225,228,219);
    private NotebookUi() {}
    static int dp(Context c, float n) { return Math.round(c.getResources().getDisplayMetrics().density * n); }
    static GradientDrawable shape(int color, int stroke, int radius) {
        GradientDrawable result = new GradientDrawable(); result.setColor(color); result.setCornerRadius(radius);
        if (stroke != 0) result.setStroke(1, stroke); return result;
    }
    static LinearLayout column(Context c) { LinearLayout result = new LinearLayout(c); result.setOrientation(LinearLayout.VERTICAL); return result; }
    static LinearLayout row(Context c) { LinearLayout result = new LinearLayout(c); result.setOrientation(LinearLayout.HORIZONTAL); result.setGravity(Gravity.CENTER_VERTICAL); return result; }
    static LinearLayout page(Activity a) {
        LinearLayout result = column(a); result.setBackgroundColor(PAPER); result.setPadding(dp(a,22),dp(a,18),dp(a,22),dp(a,12)); a.setContentView(result); return result;
    }
    static TextView text(Context c, String label, int size, int color, boolean bold) {
        TextView result = new TextView(c); result.setText(label); result.setTextSize(size); result.setTextColor(color); result.setIncludeFontPadding(false);
        if (bold) result.setTypeface(Typeface.DEFAULT, Typeface.BOLD); return result;
    }
    static void gap(LinearLayout p, int n) { p.addView(new View(p.getContext()), new LinearLayout.LayoutParams(1,dp(p.getContext(),n))); }
    static Button button(Context c, String label, boolean primary) {
        Button result = new Button(c); result.setText(label); result.setAllCaps(false); result.setTextSize(14); result.setTextColor(primary ? Color.WHITE : GREEN);
        result.setMinHeight(dp(c,44)); result.setMinimumHeight(dp(c,44)); result.setPadding(dp(c,16),dp(c,8),dp(c,16),dp(c,8));
        result.setBackground(shape(primary ? GREEN : Color.WHITE, primary ? 0 : LINE, dp(c,13))); return result;
    }
    static LinearLayout.LayoutParams weight() { return new LinearLayout.LayoutParams(0,-2,1); }
    static LinearLayout.LayoutParams full() { return new LinearLayout.LayoutParams(-1,-2); }
}
