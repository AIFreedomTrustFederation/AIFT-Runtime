package org.aift.aetherion;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Shader;
import android.view.View;
import org.aift.aetherion.core.SpectralPhase;

/** Decorative, resolution-independent Tree. The adjacent native status text is authoritative. */
final class SpectralTreeView extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();
    private SpectralPhase phase = SpectralPhase.BLACKSHIFT;
    private boolean calm;

    SpectralTreeView(Context context) {
        super(context);
        setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
    }

    void show(SpectralPhase next, boolean calmMode) {
        if (phase != next || calm != calmMode) {
            phase = next;
            calm = calmMode;
            invalidate();
        }
    }

    @Override protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        if (getWidth() == 0 || getHeight() == 0) return;
        canvas.save();
        canvas.scale(getWidth() / 320f, getHeight() / 240f);
        paint.setStyle(Paint.Style.FILL);
        paint.setShader(null);
        paint.setColor(0xFF08090E);
        canvas.drawRoundRect(0, 0, 320, 240, 16, 16, paint);
        if (!calm) {
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(0.7f);
            paint.setColor(0x26FFFFFF);
            for (int r = 24; r <= 108; r += 21) canvas.drawCircle(160, 104, r, paint);
        }
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setShader(new LinearGradient(0, 12, 0, 232,
            SpectralPhase.crownToRoot(), null, Shader.TileMode.CLAMP));
        paint.setStrokeWidth(4.5f);
        curve(canvas, 160, 207, 148, 163, 174, 96, 160, 16);
        paint.setStrokeWidth(2.1f);
        for (int i = 0; i < 5; i++) {
            float y = 158 - i * 24;
            float reach = 68 - i * 9;
            for (int side : new int[]{-1, 1}) {
                curve(canvas, 160, y, 160 + side * 25, y - 12,
                    160 + side * reach, y - 10, 160 + side * reach, y - 40);
                if (!calm) curve(canvas, 160 + side * reach * .65f, y - 17,
                    160 + side * reach, y - 18, 160 + side * (reach + 13), y - 26,
                    160 + side * (reach + 20), y - 34);
            }
        }
        for (int i = 0; i < 4; i++) {
            float reach = 18 + i * 17;
            for (int side : new int[]{-1, 1}) {
                curve(canvas, 160, 201, 160 + side * 10, 213,
                    160 + side * reach, 216, 160 + side * reach, 235);
            }
        }
        paint.setShader(null);
        for (SpectralPhase p : SpectralPhase.values()) {
            float y = 219 - p.ordinal() * 25;
            paint.setStyle(Paint.Style.FILL);
            paint.setColor(p.pigment);
            canvas.drawCircle(160, y, 4.5f, paint);
            paint.setStyle(Paint.Style.STROKE);
            paint.setColor(p.ink);
            paint.setStrokeWidth(p == phase ? 2.6f : 0.8f);
            canvas.drawCircle(160, y, p == phase ? 11 : 6.5f, paint);
            if (p == phase) {
                paint.setColor(Color.WHITE);
                paint.setStrokeWidth(1);
                canvas.drawCircle(160, y, 14, paint);
            }
        }
        canvas.restore();
    }

    private void curve(Canvas c, float x, float y, float a, float b,
                       float d, float e, float f, float g) {
        path.reset();
        path.moveTo(x, y);
        path.cubicTo(a, b, d, e, f, g);
        c.drawPath(path, paint);
    }
}
