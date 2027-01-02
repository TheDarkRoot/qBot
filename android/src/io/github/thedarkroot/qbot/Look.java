package io.github.thedarkroot.qbot;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The few pieces the app's own pages are made of, in the WebUI's look. */
final class Look {
    private Look() { }

    static int dp(Context c, int n) { return Math.round(n * c.getResources().getDisplayMetrics().density); }

    static LinearLayout.LayoutParams row(Context c, int top) {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        p.topMargin = dp(c, top);
        return p;
    }

    static LinearLayout.LayoutParams wrap(Context c, int top) {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        p.topMargin = dp(c, top);
        return p;
    }

    static TextView text(Context c, String s, int sp, boolean bold) {
        TextView t = new TextView(c);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(c.getColor(bold ? R.color.text : R.color.muted));
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.BOLD));
        t.setLineSpacing(0, 1.12f);
        return t;
    }

    static GradientDrawable box(Context c, int fill, int line, int radius) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(c, radius));
        if (line != 0) d.setStroke(dp(c, 1), line);
        return d;
    }

    static Button button(Context c, String s, boolean main, View.OnClickListener press) {
        Button b = new Button(c, null, 0);
        b.setText(s);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setGravity(Gravity.CENTER);
        b.setTypeface(Typeface.create("sans-serif-medium", Typeface.BOLD));
        b.setTextColor(main ? 0xffffffff : c.getColor(R.color.text));
        b.setMinHeight(dp(c, 50));
        b.setPadding(dp(c, 16), dp(c, 8), dp(c, 16), dp(c, 8));
        GradientDrawable shape;
        if (main) {
            shape = new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[] {0xff0e93b5, 0xff6366f1, 0xff9a4fe8});
            shape.setCornerRadius(dp(c, 16));
        } else {
            shape = box(c, c.getColor(R.color.card2), c.getColor(R.color.line), 16);
        }
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33ffffff), shape, null));
        b.setClickable(true);
        b.setFocusable(true);
        b.setOnClickListener(press);
        return b;
    }

    static ImageView logo(Context c, int size) {
        ImageView v = new ImageView(c);
        v.setImageResource(R.drawable.logo);
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(dp(c, size), dp(c, size));
        p.gravity = Gravity.CENTER_HORIZONTAL;
        v.setLayoutParams(p);
        return v;
    }
}
