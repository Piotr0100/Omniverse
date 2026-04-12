# Capsule re-entry overlay for NVIDIA digital-twins-for-fluid-simulation

This directory contains the overlay files that re-purpose the NVIDIA
Omniverse digital-twins-for-fluid-simulation blueprint (originally a
car-aero wind-tunnel demo) to visualise atmospheric re-entry on a
SpaceX Dragon capsule.

## Layout

```
digital_twins/
├── compose.override.yml         # bind-mount the overlay files into the kit container
└── usd-overlays/
    ├── capsule.stl              # inference mesh (fed to the DoMINO Triton NIM)
    ├── capsule.usda             # render mesh
    ├── capsule_override.usda    # USD layer: hides AllVehicles, spawns HypersonicCapsule
    └── world_rtwt_minimal.usda  # root USD with capsule_override.usda prepended to subLayers
```

## How it works

Upstream's `rtdt-kit-app` image ships a baked `/home/ubuntu/usd/` directory
(`world_rtwt_minimal.usda`, `world_rtwt_Main_v1.usda`, `HeroCars/`, etc.)
with no bind-mount, so anything you put there with `docker cp` evaporates
on `docker compose up --force-recreate`.

`compose.override.yml`:

1. Points `STL_PATH_FORMAT=/home/ubuntu/usd/capsule.stl` so every
   `car_model_id` that the controller would interpolate into
   `detailed_car_{}/aero_suv_low.stl` instead resolves to the capsule
   mesh. `str.format()` on a literal without `{}` returns the literal
   unchanged, so all five car-enum IDs (Truck/SUV/Electric/Sedan/Concept)
   now point at the capsule and the car-picker becomes a no-op.
2. Bind-mounts the four overlay files read-only over the corresponding
   paths inside the container, so the changes survive container recreate.

`world_rtwt_minimal.usda` vs upstream: a single line prepended to the
`subLayers` list (`@./capsule_override.usda@`). Being first, it wins
composition against the base `world_rtwt_Main_v1.usda` layer.

`capsule_override.usda`:

```usda
over "World"
{
    over "AllVehicles"   { token visibility = "invisible" }    # hide every car
    def Xform "HypersonicCapsule" (kind = "component")
    {
        double3 xformOp:translate = (0, -190, 50)              # where the car used to sit
        def "CapsuleMesh" (prepend references = @./capsule.usda@) {}
    }
}
```

## Usage

```bash
# from the digital_twins/ checkout on the host:
cp -r <this repo>/digital_twins/usd-overlays /home/<user>/digital_twins/
cp    <this repo>/digital_twins/compose.override.yml /home/<user>/digital_twins/
docker compose -f compose.yml -f compose.override.yml up -d kit
```

To revert to car mode, `docker compose -f compose.yml up -d kit`.
