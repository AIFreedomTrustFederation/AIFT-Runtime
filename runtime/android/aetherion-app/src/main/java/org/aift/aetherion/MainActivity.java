package org.aift.aetherion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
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
import org.aift.aetherion.core.RuntimeState;

/** First-run and control screen. Shows only what the service reports; claims nothing else. */
public final class MainActivity extends Activity {
    private final Handler ui = new Handler(Looper.getMainLooper());
    private TextView state, detail, reply;
    private CheckBox license;
    private Model candidate;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        col.setPadding(pad, pad, pad, pad);
        TextView title = text("Aetherion — on-device intelligence", 22);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        col.addView(title);
        col.addView(text("Runs a language model on this phone. No account, no subscription, nothing sent to a cloud AI.", 14));
        state = text("", 18);
        state.setTypeface(Typeface.DEFAULT_BOLD);
        col.addView(state);
        detail = text("", 14);
        col.addView(detail);
        license = new CheckBox(this);
        col.addView(license);
        col.addView(button("Set up (check device, download and verify the model)", v -> {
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
        col.addView(button("Start", v -> send(AetherionService.ACTION_START)));
        col.addView(button("Test inference (loads the model if it is resting)", v -> send(AetherionService.ACTION_TEST)));
        col.addView(button("Stop", v -> send(AetherionService.ACTION_STOP)));
        col.addView(button("Export diagnostics", v -> {
            Intent share = new Intent(Intent.ACTION_SEND).setType("application/json")
                .putExtra(Intent.EXTRA_TEXT, AetherionService.diagnostics(this));
            startActivity(Intent.createChooser(share, "Aetherion diagnostics"));
        }));
        col.addView(button("Delete all Aetherion data", v -> new AlertDialog.Builder(this)
            .setMessage("Delete the downloaded model, runtime keys and logs from this device? This cannot be undone.")
            .setPositiveButton("Delete", (d, w) -> send(AetherionService.ACTION_DELETE))
            .setNegativeButton("Cancel", null).show()));
        reply = text("", 14);
        col.addView(reply);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(col);
        setContentView(scroll);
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
            candidate = defaultCandidate(); // setup chose a model for this device: show its licence
            if (candidate != null) {
                license.setVisibility(View.VISIBLE);
                license.setText("I accept the " + candidate.licenseId + " licence of " + candidate.name + " (" + candidate.licenseUrl + ")");
            }
        }
        state.setText(label(s.state));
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
        detail.setText(b.toString());
        reply.setText(s.lastReply == null ? "" : "Last local reply: " + s.lastReply);
        ui.postDelayed(this::refresh, 1000);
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
        t.setPadding(0, 8, 0, 8);
        return t;
    }

    private Button button(String label, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setOnClickListener(l);
        return b;
    }
}
