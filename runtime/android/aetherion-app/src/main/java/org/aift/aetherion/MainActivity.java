package org.aift.aetherion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.content.res.ColorStateList;
import android.view.Gravity;
import android.view.WindowInsets;
import android.widget.Switch;
import android.widget.EditText;
import android.text.Editable;
import android.text.InputType;
import android.text.InputFilter;
import android.text.TextWatcher;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import org.aift.aetherion.core.Catalog;
import org.aift.aetherion.core.Model;
import org.aift.aetherion.core.MaintenanceGate;
import org.aift.aetherion.core.NativeChat;
import org.aift.aetherion.core.RuntimeState;
import org.aift.aetherion.core.SpectralPhase;

/** First-run and control screen. Shows only what the service reports; claims nothing else. */
public final class MainActivity extends Activity {
    private final Handler ui = new Handler(Looper.getMainLooper());
    private static final int INK = 0xFFF7F6FF, MUTED = 0xFFC1C5D4, SURFACE = 0xFF10131D;
    private TextView state, detail, reply, phaseLabel;
    private SpectralTreeView tree;
    private EditText composer;
    private Switch sessionContext;
    private Button sendChat, stopChat, clearChat;
    private TextView chatStatus, chatExchange;
    private boolean calm;
    private CheckBox license;
    private Model candidate;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
        calm = getSharedPreferences("aetherion", MODE_PRIVATE).getBoolean("spectral_calm", false);
        getWindow().setStatusBarColor(0xFF08090E);
        getWindow().setNavigationBarColor(0xFF000000);
        getWindow().getDecorView().setSystemUiVisibility(0);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(dp(16), dp(20), dp(16), dp(24));
        col.setBackground(new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
            new int[]{0xFF28213F, 0xFF100D26, 0xFF081827, 0xFF071D13, 0xFF221208, 0xFF18060B, 0xFF000000}));
        TextView title = text("AETHERION", 28);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setLetterSpacing(.14f);
        title.setGravity(Gravity.CENTER);
        col.addView(title);
        TextView subtitle = text("Sovereign Federation Intelligence", 14);
        subtitle.setTextColor(MUTED);
        subtitle.setGravity(Gravity.CENTER);
        col.addView(subtitle);

        tree = new SpectralTreeView(this);
        col.addView(tree, new LinearLayout.LayoutParams(-1, dp(228)));
        phaseLabel = text("", 13);
        phaseLabel.setGravity(Gravity.CENTER);
        phaseLabel.setTypeface(Typeface.DEFAULT_BOLD);
        col.addView(phaseLabel);
        col.addView(button("Explore the spectrum · seven movements", SpectralPhase.VIOLET, v -> {
            StringBuilder legend = new StringBuilder();
            for (SpectralPhase p : SpectralPhase.values()) {
                if (legend.length() > 0) legend.append("\n\n");
                legend.append(p.title).append(" · ").append(p.movement);
            }
            new AlertDialog.Builder(this).setTitle("The Spectrum of Emergence")
                .setMessage(legend + "\n\nSymbolic design vocabulary. The runtime status below is authoritative.")
                .setPositiveButton("Close", null).show();
        }));
        Switch calmSwitch = new Switch(this);
        calmSwitch.setText("Calm mode · simplified tree");
        calmSwitch.setTextColor(INK);
        calmSwitch.setMinHeight(dp(48));
        calmSwitch.setChecked(calm);
        calmSwitch.setOnCheckedChangeListener((v, checked) -> {
            calm = checked;
            getSharedPreferences("aetherion", MODE_PRIVATE).edit().putBoolean("spectral_calm", checked).apply();
            tree.show(SpectralPhase.forState(AetherionService.STATUS.state), calm);
        });
        col.addView(calmSwitch);

        LinearLayout runtime = panel(col, "LOCAL RUNTIME", SpectralPhase.GREENSHIFT);
        state = text("", 20);
        state.setTypeface(Typeface.DEFAULT_BOLD);
        state.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        runtime.addView(state);
        detail = text("", 14);
        detail.setTextIsSelectable(true);
        runtime.addView(detail);
        runtime.addView(button("Start local intelligence", SpectralPhase.GREENSHIFT, v -> send(AetherionService.ACTION_START)));
        runtime.addView(button("Stop / rest", SpectralPhase.REDSHIFT, v -> send(AetherionService.ACTION_STOP)));

        LinearLayout setup = panel(col, "FOUNDATION · SETUP", SpectralPhase.REDSHIFT);
        setup.addView(text("First check this device. Review the selected model licence before downloading. If the selected model changes, review and accept its licence separately. Watch Local Runtime above for progress and recovery guidance.", 14));
        license = new CheckBox(this);
        license.setTextColor(INK);
        license.setMinHeight(dp(48));
        setup.addView(license);
        setup.addView(button("Check device / set up model", SpectralPhase.SACRAL, v -> {
            MaintenanceGate.Lease lease = UpdateApplication.MAINTENANCE.tryWork();
            if (lease == null) {
                updatePreparing();
                return;
            }
            try {
                if (candidate != null && license.isChecked() &&
                    !getSharedPreferences("aetherion", MODE_PRIVATE).edit()
                    .putString("license_accepted:" + candidate.id, candidate.licenseId).commit()) {
                    Toast.makeText(this, "Could not save model licence choice.", Toast.LENGTH_SHORT).show();
                    return;
                }
                send(AetherionService.ACTION_SETUP);
            } finally { lease.close(); }
        }));

        LinearLayout intelligence = panel(col, "INTELLIGENCE", SpectralPhase.BLUESHIFT);
        intelligence.addView(text("Ask your local model. Session context is optional and is never saved as conversation memory.", 14));
        sessionContext = new Switch(this);
        sessionContext.setText("Use previous messages in this session");
        sessionContext.setTextColor(INK);
        sessionContext.setMinHeight(dp(48));
        sessionContext.setChecked(AetherionService.STATUS.chatUseContext);
        sessionContext.setOnCheckedChangeListener((v, enabled) -> AetherionService.setChatContextEnabled(enabled));
        intelligence.addView(sessionContext);
        TextView contextNote = text("Off by default. Only complete exchanges that fit the local context are reused. Turning it off, stopping or clearing ends that context.", 13);
        contextNote.setTextColor(MUTED);
        intelligence.addView(contextNote);
        chatStatus = text("", 13);
        chatStatus.setTextColor(MUTED);
        chatStatus.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        intelligence.addView(chatStatus);
        chatExchange = text("", 15);
        chatExchange.setTextIsSelectable(true);
        intelligence.addView(chatExchange);
        composer = new EditText(this);
        composer.setTextColor(INK);
        composer.setHintTextColor(MUTED);
        composer.setHint("Enter a message");
        composer.setTextSize(16);
        composer.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        composer.setFilters(new InputFilter[]{new InputFilter.LengthFilter(1024)});
        composer.setMinLines(2);
        composer.setMaxLines(5);
        composer.setPadding(dp(12), dp(10), dp(12), dp(10));
        composer.setBackground(surface(0xFF1C2030, SpectralPhase.BLUESHIFT.pigment, 12));
        composer.setContentDescription("Local message");
        // System state saving stays off: the unsent draft lives only in process memory (STATUS),
        // so it survives rotation and recreation but is never written to a Bundle or to disk.
        composer.setSaveEnabled(false);
        String draft = AetherionService.STATUS.chatDraft;
        if (draft != null) composer.setText(draft);
        composer.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence t, int start, int count, int after) {}
            @Override public void onTextChanged(CharSequence t, int start, int before, int count) {}
            @Override public void afterTextChanged(Editable e) {
                AetherionService.STATUS.chatDraft = e.length() == 0 ? null : e.toString();
            }
        });
        intelligence.addView(composer, new LinearLayout.LayoutParams(-1, -2));
        sendChat = button("Send to local model", SpectralPhase.BLUESHIFT, v -> {
            AetherionService.Status s = AetherionService.STATUS;
            String prompt = composer.getText().toString();
            int size = prompt.getBytes(StandardCharsets.UTF_8).length;
            int budget = s.chatBudget;
            if (prompt.trim().isEmpty()) {
                composer.setError("Enter a message.");
                return;
            }
            if (size > (budget > 0 ? budget : NativeChat.MAX_PROMPT_BYTES)) {
                composer.setError("Message is too long for the local context ("
                    + (budget > 0 ? budget : NativeChat.MAX_PROMPT_BYTES) + " UTF-8 bytes).");
                return;
            }
            if (s.chatBusy || s.chatDispatching) return;
            MaintenanceGate.Lease lease = UpdateApplication.MAINTENANCE.tryWork();
            if (lease == null) {
                updatePreparing();
                return;
            }
            try {
                Intent request = new Intent(this, AetherionService.class).setAction(AetherionService.ACTION_CHAT)
                    .putExtra(AetherionService.EXTRA_PROMPT, prompt);
                // Stay disabled until the service accepts or refuses. The composer keeps the text
                // until acceptance, so a refused or ignored send never loses the message.
                s.chatDispatchedAt = SystemClock.elapsedRealtime();
                s.chatDispatching = true;
                sendChat.setEnabled(false);
                startForegroundService(request);
            } catch (RuntimeException e) {
                s.chatDispatching = false;
                sendChat.setEnabled(true);
                Toast.makeText(this, "Could not reach the local runtime service. Your message was kept.", Toast.LENGTH_SHORT).show();
            } finally { lease.close(); }
        });
        intelligence.addView(sendChat);
        stopChat = button("Stop this reply", SpectralPhase.REDSHIFT, v -> {
            if (!AetherionService.cancelChat(AetherionService.STATUS.chatRequestId)) stopChat.setEnabled(false);
        });
        stopChat.setContentDescription("Stop only the reply that is being generated now");
        stopChat.setVisibility(View.GONE);
        intelligence.addView(stopChat);
        clearChat = button("Clear exchange and session context", SpectralPhase.INDIGO, v -> {
            AetherionService.Status s = AetherionService.STATUS;
            if (!s.chatBusy && !s.chatDispatching) {
                AetherionService.clearChatContext();
                s.chatPrompt = null;
                s.chatReply = null;
                s.chatError = null;
                s.chatPhase = null;
                s.chatDraft = null;
                composer.setText("");
                setIfChanged(chatExchange, "");
            }
        });
        intelligence.addView(clearChat);
        intelligence.addView(button("Test local inference", SpectralPhase.BLUESHIFT, v -> send(AetherionService.ACTION_TEST)));
        reply = text("", 15);
        reply.setTextIsSelectable(true);
        intelligence.addView(reply);

        LinearLayout ownership = panel(col, "SOVEREIGNTY · DEVICE CONTROL", SpectralPhase.SOLAR);
        ownership.addView(button("Export diagnostics", SpectralPhase.INDIGO, v -> {
            Intent share = new Intent(Intent.ACTION_SEND).setType("application/json")
                .putExtra(Intent.EXTRA_TEXT, AetherionService.diagnostics(this));
            startActivity(Intent.createChooser(share, "Aetherion diagnostics"));
        }));
        ownership.addView(button("Delete all Aetherion data", SpectralPhase.REDSHIFT, v -> new AlertDialog.Builder(this)
            .setMessage("Delete the downloaded model, runtime keys and logs from this device? This cannot be undone.")
            .setPositiveButton("Delete", (d, w) -> send(AetherionService.ACTION_DELETE))
            .setNegativeButton("Cancel", null).show()));
        TextView footer = text("BLACKSHIFT  ·  GREENSHIFT  ·  WHITESHIFT", 11);
        footer.setTextColor(MUTED);
        footer.setGravity(Gravity.CENTER);
        col.addView(footer);
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(0xFF000000);
        scroll.addView(col);
        if (Build.VERSION.SDK_INT >= 30) {
            scroll.setOnApplyWindowInsetsListener((v, insets) -> {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                android.graphics.Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
                v.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, keyboard.bottom));
                return insets;
            });
        } else {
            scroll.setFitsSystemWindows(true);
        }
        setContentView(scroll);
        scroll.requestApplyInsets();
        candidate = defaultCandidate();
        if (candidate != null) {
            license.setText("I accept the " + candidate.licenseId + " licence of " + candidate.name + " (" + candidate.licenseUrl + ")");
        } else {
            license.setVisibility(View.GONE);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        AetherionService.primeChatBudget(this); // exact limit for the installed model, no loading
        ui.post(this::refresh);
    }

    @Override
    protected void onPause() {
        ui.removeCallbacksAndMessages(null);
        super.onPause();
    }

    private void refresh() {
        ((UpdateApplication) getApplication()).offer();
        AetherionService.Status s = AetherionService.STATUS;
        if (s.modelId != null && (candidate == null || !candidate.id.equals(s.modelId))) {
            // A checked box for one model must never carry consent to another model.
            license.setChecked(false);
            candidate = defaultCandidate(); // setup chose a model for this device: show its licence
            if (candidate != null) {
                license.setVisibility(View.VISIBLE);
                license.setText("I accept the " + candidate.licenseId + " licence of " + candidate.name + " (" + candidate.licenseUrl + ")");
            } else {
                license.setVisibility(View.GONE);
            }
        }
        SpectralPhase phase = SpectralPhase.forState(s.state);
        tree.show(phase, calm);
        setIfChanged(phaseLabel, phase.title + " · " + phase.movement);
        phaseLabel.setTextColor(phase.ink);
        setIfChanged(state, (SpectralPhase.attention(s.state) ? "Attention · " : "") + label(s.state));
        state.setTextColor(SpectralPhase.attention(s.state) ? 0xFFFFA69C : INK);
        StringBuilder b = new StringBuilder(String.valueOf(s.reason));
        if (s.state == RuntimeState.PROVISIONING && s.downloadTotal > 0) {
            b.append("\n").append(s.downloadDone >> 20).append(" / ").append(s.downloadTotal >> 20).append(" MiB");
        }
        if (s.tokensPerSecond != null) b.append("\nMeasured: ").append(String.format("%.1f", s.tokensPerSecond)).append(" tokens/s generation");
        if (s.crashes > 0) b.append("\nRecovered from ").append(s.crashes).append(" runtime exit(s)");
        if (!s.admission.isEmpty()) b.append("\n").append(s.admission);
        b.append("\nBrowser gateway: ").append(s.gateway);
        if (s.pairingCode != null && System.currentTimeMillis() < s.pairingExpires) {
            b.append("\n\nPairing code ").append(s.pairingCode).append(" for ").append(s.pairingOrigin)
                .append(" — enter it there only if you started pairing (").append((s.pairingExpires - System.currentTimeMillis()) / 1000)
                .append(" s left)");
        }
        setIfChanged(detail, b.toString());
        setIfChanged(reply, s.lastReply == null ? "No local test response yet." : "Last local test reply: " + s.lastReply);
        if (s.chatDispatching && SystemClock.elapsedRealtime() - s.chatDispatchedAt > 15_000) {
            s.chatDispatching = false; // the service never answered; keep the draft and allow a retry
        }
        // The service consumed the draft it accepted: clear the composer only then.
        if (s.chatDraft == null && composer.length() > 0) composer.setText("");
        boolean waiting = s.chatBusy || s.chatDispatching;
        sendChat.setEnabled(!waiting);
        sendChat.setVisibility(s.chatBusy ? View.GONE : View.VISIBLE);
        stopChat.setVisibility(s.chatBusy ? View.VISIBLE : View.GONE);
        stopChat.setEnabled(s.chatBusy && !"stopping".equals(s.chatPhase));
        clearChat.setEnabled(!waiting);
        sessionContext.setEnabled(!waiting);
        if (sessionContext.isChecked() != s.chatUseContext) sessionContext.setChecked(s.chatUseContext);
        // chatBudget is primed from the verified installed model (primeChatBudget), so zero means
        // no model is installed rather than "runtime not created yet".
        setIfChanged(chatStatus, s.chatBusy ? phaseText(s.chatPhase) + " · Stop ends only this reply."
            : s.chatDispatching ? "Sending to the local runtime…"
            : s.chatBudget > 0 ? "Local prompt limit: " + s.chatBudget + " UTF-8 bytes."
            : "Set up a model first.");
        String exchange = s.chatPrompt == null ? "" : "You\n" + s.chatPrompt;
        if (s.chatReply != null) exchange += "\n\nAetherion" + (s.chatBusy ? " (generating…)" : "") + "\n" + s.chatReply
            + "\n\nPrevious complete exchanges included: " + s.chatIncludedPairs;
        if (!s.chatBusy && s.chatPhase != null && !"complete".equals(s.chatPhase) && s.chatPrompt != null)
            exchange += "\n\nReply " + s.chatPhase + (s.chatReply != null ? "; this partial reply is not added to session context." : ".");
        if (s.chatError != null) exchange += "\n\nLocal request could not complete: " + s.chatError;
        setIfChanged(chatExchange, exchange);
        // Refresh often only while a reply is streaming; otherwise once a second to save battery.
        ui.postDelayed(this::refresh, s.chatBusy ? 250 : 1000);
    }

    private static String phaseText(String phase) {
        if ("queued".equals(phase)) return "Waiting to start locally";
        if ("generating".equals(phase)) return "Generating locally";
        if ("stopping".equals(phase)) return "Stopping this reply";
        return "Local request in progress";
    }

    private static String label(RuntimeState st) {
        switch (st) {
            case READY: return "Ready";
            case IDLE: return "Idle · model resting";
            case LOADING: return "Loading model…";
            case GENERATING: return "Generating…";
            case PROVISIONING: return "Downloading and verifying…";
            case DISCOVERING: return "Checking this device…";
            case RECOVERING: return "Recovering…";
            case DEGRADED: return "Needs attention";
            case OFFLINE: return "Offline";
            case ERROR: return "Error";
            case CANCELLING: return "Stopping…";
            default: return "Not set up";
        }
    }

    private Model defaultCandidate() {
        try (InputStream in = getAssets().open("aetherion-models.v1.json")) {
            java.io.ByteArrayOutputStream b = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            Catalog c = Catalog.parse(b.toString(StandardCharsets.UTF_8.name()));
            String id = AetherionService.STATUS.modelId != null ? AetherionService.STATUS.modelId : c.communityDefaults.get("lightweight");
            return c.byId(id);
        } catch (Exception e) {
            return null;
        }
    }

    private void updatePreparing() {
        Toast.makeText(this, "Aetherion is preparing an update. Try again shortly.", Toast.LENGTH_SHORT).show();
    }

    private void send(String action) {
        MaintenanceGate.Lease lease = UpdateApplication.MAINTENANCE.tryWork();
        if (lease == null) {
            updatePreparing();
            return;
        }
        try {
            Intent i = new Intent(this, AetherionService.class).setAction(action);
            startForegroundService(i);
        } finally { lease.close(); }
    }

    private TextView text(String s, int sp) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(INK);
        t.setPadding(0, dp(8), 0, dp(8));
        return t;
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static void setIfChanged(TextView view, String text) {
        if (!text.contentEquals(view.getText())) view.setText(text);
    }

    private GradientDrawable surface(int color, int border, int radius) {
        GradientDrawable result = new GradientDrawable();
        result.setColor(color);
        result.setCornerRadius(dp(radius));
        result.setStroke(dp(1), border);
        return result;
    }

    private LinearLayout panel(LinearLayout parent, String title, SpectralPhase phase) {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(14), dp(10), dp(14), dp(12));
        card.setBackground(surface(SURFACE, phase.pigment, 16));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(14);
        parent.addView(card, lp);
        TextView heading = text(title, 12);
        heading.setTextColor(phase.ink);
        heading.setTypeface(Typeface.DEFAULT_BOLD);
        heading.setLetterSpacing(.09f);
        heading.setAccessibilityHeading(true);
        card.addView(heading);
        return card;
    }

    private Button button(String label, SpectralPhase phase, View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(15);
        b.setTextColor(INK);
        b.setMinHeight(dp(52));
        b.setMinimumHeight(dp(52));
        b.setPadding(dp(14), dp(10), dp(14), dp(10));
        GradientDrawable base = surface(0xFF1C2030, phase.pigment, 11);
        b.setBackground(new android.graphics.drawable.RippleDrawable(
            ColorStateList.valueOf(0x44FFFFFF), base, null));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(7);
        lp.bottomMargin = dp(3);
        b.setLayoutParams(lp);
        b.setOnClickListener(listener);
        return b;
    }
}
