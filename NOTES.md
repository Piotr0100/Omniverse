# Hypersonic re-entry on NVIDIA Omniverse Digital-Twins — session notes

Branch: `claude/make-jupyter-public-wi3qX`

Adaptation of the NVIDIA `digital-twins-for-fluid-simulation` blueprint
(originally a car wind-tunnel demo) into a SpaceX Dragon capsule
atmospheric re-entry visualiser.

---

## What's in the repo

| Path | Purpose |
|---|---|
| `domino_triton_proxy.py` | Mock DoMINO Triton server. Intercepts Kit's Triton V2 HTTP inference requests and returns synthetic CFD fields (velocity, pressure, SDF, TKE, turbulent viscosity) sized to whatever mesh it receives. Useful when the real `aeronim` NIM is unavailable or gives bad output for re-entry geometry. |
| `fix_webrtc_ws_patch.sh` | Idempotent runtime patch for `digital_twins-web-1`'s `index.html`. Installs a conditional `WebSocket` shim: localhost traffic goes direct to Kit `:49100`; external traffic gets upgraded to `wss://host:443/sign_in` so the host-nginx TLS proxy can forward it. Replaces the unconditional `ws:// → :443` rewrite that the original deployment had, which broke both local VNC access AND external access (plain `ws://` against a TLS port). |
| `digital_twins/README.md` | One-page explainer for the overlay approach. |
| `digital_twins/compose.override.yml` | Bind-mounts the overlay files over the paths baked into the `rtdt-kit-app` image, and overrides `STL_PATH_FORMAT=/home/ubuntu/usd/capsule.stl` so every `car_model_id` resolves to the capsule. Surviving `docker compose up -d --force-recreate kit`. |
| `digital_twins/usd-overlays/capsule.stl` | Dragon capsule inference mesh. **Units: metres** (raw STL convention, matches what DoMINO expects). 8,636 triangles. |
| `digital_twins/usd-overlays/capsule.usda` | Dragon capsule visible mesh. **Units: centimetres** (bbox ≈ 0..380 cm, centroid ~175 cm on X). |
| `digital_twins/usd-overlays/capsule_override.usda` | Sublayer with the re-entry customisations (capsule Xform, lights, camera, CAE/Seeds/colormap overrides). Bind-mounted into the kit container. |
| `digital_twins/usd-overlays/world_rtwt_minimal.usda` | Root USD that Kit loads. Bind-mounted over the baked-in version. Currently a WIP bare-scene variant — **revert to NVIDIA's original minimal.usda before continuing** (see "Next steps"). |
| `digital_twins/usd-overlays/reentry_scene.usda` | Early sketch of a from-zero scene. Not currently used. |
| `digital_twins/web-overlay/index.html` | Draft of a from-scratch Dragon UI shell that re-uses the existing WebRTC bundle. Not deployed. |

---

## What got solved

### 1. VNC 3D was blank (commit `28e483b`)

Symptom: UI loaded but 3D viewport pure white. Root cause: the deployed
`index.html` had an unconditional `WebSocket` monkey-patch rewriting
`ws://host:49100 → ws://host:443`. `:443` is a TLS-only nginx listener, so
the plain-`ws://` handshake failed silently on every origin (local VNC
and external).

`fix_webrtc_ws_patch.sh` installs a conditional patch:
- `localhost`/`127.0.0.1`/`::1` → leave the URL alone, Kit listens on
  `:49100` on loopback.
- Everything else → `wss://host:443/sign_in`, matches the host nginx
  TLS config that proxies `/sign_in` upstream to Kit.

It also `chmod 644`s the patched file because `docker cp` from `mktemp`
inherits `0600` and nginx runs as non-root (that caused the "Restore
previous session?" + 403 the user saw mid-session).

### 2. Capsule asset + inference swap (commit `45ab64a`)

The NVIDIA `rtdt-kit-app` image has `/home/ubuntu/usd/` baked in (no
bind-mount). `docker cp` survives a restart but not a `--force-recreate`.

The overlay bundles in
`digital_twins/usd-overlays/` + `compose.override.yml` bind-mount the
four files we need (`capsule.stl`, `capsule.usda`,
`capsule_override.usda`, `world_rtwt_minimal.usda`) read-only over the
image, so the customisation survives every recreate.

`STL_PATH_FORMAT=/home/ubuntu/usd/capsule.stl` in the compose override
means every `car_model_id` that the Kit controller would normally
interpolate into `/data/low_res/detailed_car_{}/aero_suv_low.stl`
resolves to the capsule instead — the car picker becomes a no-op.

### 3. Capsule orientation

With no rotation, the capsule's `-X` (the blunt heat-shield end by
vertex-density analysis) points at world `-X`, which is the upstream
side in this scene (proxy freestream is `+X`). **No rotation needed on
the HypersonicCapsule Xform**.

---

## What stayed broken — and what we now know about it

### The "1/10 scale" curve-trace mystery

Every time the override *looked* right in Volume/Slice, the Curve Trace
streamlines rendered on a mesh ~10× smaller than the visible capsule,
sitting in empty space to the side.

After the session we traced it to the **scale contract** NVIDIA
authored between `ConceptCar01.usd` (the car USD), `aero_suv_low.stl`
(the car inference STL), and `CaeVisualization.usda` (the CFD scope).
The scope carries `rotateXYZ=(0,0,90), scale=(100,100,100),
translate=(-1.56, 0.84, 0.25)`, and `Seeds` carries an additional
`scale=(0.1,0.1,0.1)`. Every CFD visualisation path (Volume, Slice,
Streamlines, Flow) composes those differently, and the result is only
"1:1 with the visible mesh" if **the visible USD is authored with the
same implicit scale contract the car USD uses.**

We never read `ConceptCar01.usd` (binary USD, and Jupyter went down
before we could `usdcat` it) so we don't know its exact authored units
and xformOp chain. Every attempt to compensate by tuning the capsule
xform, the CAE xform, or rescaling the STL fixed one path and broke
another.

## Next steps (the clean path forward)

1. Bring the Brev instance back (or deploy somewhere equivalent). Run
   the stack from `digital_twins/compose.override.yml`.

2. **Read the car's scale contract.**
   ```bash
   docker exec digital_twins-kit-1 sh -c '
     /app/kit/python/bin/python3 -c "
     from pxr import Usd
     s = Usd.Stage.Open(\"/home/ubuntu/usd/HeroCars/ConceptCar01.usd\")
     print(\"metersPerUnit:\", s.GetMetadata(\"metersPerUnit\"))
     for p in s.Traverse():
         ops = p.GetAttribute(\"xformOpOrder\")
         if ops.IsValid() and ops.Get():
             print(p.GetPath(), list(ops.Get()))
             for on in ops.Get():
                 a = p.GetAttribute(on); print(\"  \", on, a.Get())
     "'
   ```
   Note down the units, every `xformOp:*` on the car path, and the
   authored bbox.

3. **Rewrite `capsule.usda` to match exactly** — same
   `metersPerUnit`, same xformOp chain, same bbox convention. If the
   car USD is authored in metres with a net `xformOp:scale=100`, the
   capsule USD needs to be too. If it's in cm with no scale, same.

4. **Leave `CaeVisualization.usda` untouched.** No scope overrides. No
   Seeds overrides. Revert `world_rtwt_minimal.usda` to NVIDIA's
   original (it still lives in the baked image at
   `/home/ubuntu/usd/world_rtwt_minimal.usda` before our bind-mount —
   bring it back locally with
   `docker cp digital_twins-kit-1:/path/ ...`).

5. **Minimal `capsule_override.usda`:**
   - `over "AllVehicles" { token visibility = "invisible" }`
   - `def Xform "HypersonicCapsule"` with the exact translate the car
     had (likely the `AllVehicles/HeroVehicles/Concept_Car`
     transform — read it from the scene).
   - Nothing else. No lights. No camera overrides. No colormap
     overrides. No CAE overrides.

6. Verify Curve Trace / Volume / Volume Trace / Slice all render on
   top of the capsule at 1:1. Once they do, proceed with the
   re-entry-specific polish (non-linear colormap, bow-shock
   hemisphere, HUD, Dragon silhouette, space backdrop).

7. The Dragon UI shell in `digital_twins/web-overlay/index.html` is
   a usable starting point — just needs deployment via a `docker cp`
   or a second bind-mount over `/usr/share/nginx/html/index.html`.
   Keep the conditional WS patch from `fix_webrtc_ws_patch.sh` baked
   in (it already is, copy-pasted at the top of the overlay HTML).

---

## Reproducibility notes

* The Triton proxy is not currently wired in; the kit container talks
  to the real NVIDIA DoMINO NIM `aeronim:8080` via the compose network.
  Proxy is there for when we want to mock or for re-entry-specific
  physics that DoMINO's car model doesn't cover.

* The compose override file assumes the host has
  `/home/shadeform/digital_twins/` as the project root (Brev default).
  Update the bind-mount source paths if running elsewhere.

* Jupyter access (the user's remote-control channel while Kit is
  running) was established by making port 8888's Brev secure link
  public. When that link disappears (NVIDIA kills the instance,
  instance restarts, etc.), re-publish it and the `jkernel.py` helper
  in `/tmp` can drive the container again.
