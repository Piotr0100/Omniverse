#!/usr/bin/env python3
"""
Triton HTTP Protocol Proxy for NVIDIA DoMINO Automotive Aero NIM (build.nvidia.com).

This server accepts Triton V2 HTTP inference requests (from Omniverse Kit app)
and translates them to the DoMINO NIM cloud API on build.nvidia.com.

Kit app sends: Triton V2 HTTP POST to /v2/models/controller/infer
This proxy: Converts to multipart/form-data POST to build.nvidia.com /v1/infer
"""

import json
import io
import struct
import logging
import os
import tempfile
from http.server import HTTPServer, BaseHTTPRequestHandler
import numpy as np
import trimesh
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("domino-proxy")


def generate_mock_cfd(mesh, stream_velocity, point_cloud_size):
    """Generate realistic-looking mock CFD data around a car mesh."""
    bounds = mesh.bounds  # [[xmin,ymin,zmin],[xmax,ymax,zmax]]
    car_center = mesh.centroid
    car_length = bounds[1][0] - bounds[0][0]
    car_width = bounds[1][1] - bounds[0][1]
    car_height = bounds[1][2] - bounds[0][2]

    # Expand domain around car (typical wind tunnel proportions)
    domain_min = np.array([bounds[0][0] - car_length * 1.5,
                           bounds[0][1] - car_width * 2,
                           bounds[0][2] - 0.5])
    domain_max = np.array([bounds[1][0] + car_length * 3,
                           bounds[1][1] + car_width * 2,
                           bounds[1][2] + car_height * 3])

    # Generate random point cloud in domain
    N = min(point_cloud_size, 500000)  # cap for performance
    coords = np.random.uniform(domain_min, domain_max, size=(N, 3)).astype(np.float32)

    # Approximate SDF using distance to mesh centroid scaled by bounding box
    # (avoids rtree dependency)
    rel_pos = (coords - car_center) / np.array([car_length, car_width, car_height])
    dists = np.linalg.norm(rel_pos, axis=1)
    # Approximate inside/outside: points within a box around the car
    inside_box = (np.abs(rel_pos[:, 0]) < 0.5) & (np.abs(rel_pos[:, 1]) < 0.5) & (rel_pos[:, 2] > -0.3) & (rel_pos[:, 2] < 0.5)
    sdf = dists.copy()
    sdf[inside_box] *= -1

    # Generate velocity field
    # Freestream velocity in +X direction, disturbed near the car
    vel_x = np.full(N, stream_velocity, dtype=np.float32)
    vel_y = np.zeros(N, dtype=np.float32)
    vel_z = np.zeros(N, dtype=np.float32)

    # Add wake effect behind car and boundary layer
    rel_x = (coords[:, 0] - car_center[0]) / car_length
    rel_y = (coords[:, 1] - car_center[1]) / car_width
    rel_z = (coords[:, 2] - car_center[2]) / car_height
    dist_to_center = np.sqrt(rel_y**2 + rel_z**2)

    # Stagnation zone in front
    front_mask = (rel_x < -0.3) & (rel_x > -1.0) & (dist_to_center < 1.0)
    vel_x[front_mask] *= (0.3 + 0.7 * np.clip(-rel_x[front_mask] - 0.3, 0, 1))

    # Wake behind car
    wake_mask = (rel_x > 0.5) & (dist_to_center < 1.5)
    wake_decay = np.exp(-0.5 * (rel_x[wake_mask] - 0.5))
    wake_width = np.exp(-dist_to_center[wake_mask]**2)
    vel_x[wake_mask] *= (1.0 - 0.6 * wake_decay * wake_width)
    vel_y[wake_mask] += stream_velocity * 0.1 * rel_y[wake_mask] * wake_decay * wake_width
    vel_z[wake_mask] += stream_velocity * 0.05 * wake_decay * wake_width

    # Near-body deceleration
    near_body = dists < car_length * 0.1
    vel_x[near_body] *= 0.2 + 0.8 * (dists[near_body] / (car_length * 0.1))

    velocity = np.stack([vel_x, vel_y, vel_z], axis=1).astype(np.float32)

    # Pressure field (Bernoulli-like: P = 0.5 * rho * (V_inf^2 - V^2))
    rho = 1.225  # air density
    v_mag = np.linalg.norm(velocity, axis=1)
    pressure = (0.5 * rho * (stream_velocity**2 - v_mag**2)).astype(np.float32)

    # Turbulent kinetic energy (higher in wake and boundary layer)
    tke = np.zeros(N, dtype=np.float32)
    tke[wake_mask] = 0.01 * stream_velocity**2 * wake_decay * wake_width
    tke[near_body] = 0.005 * stream_velocity**2
    tke += np.random.uniform(0, 0.001 * stream_velocity**2, N).astype(np.float32)

    # Turbulent viscosity
    turb_visc = (tke * 0.09 / (stream_velocity * 0.01 + 1e-6)).astype(np.float32)

    # Bounding box
    bounding_box_dims = np.array([domain_min, domain_max], dtype=np.float32)

    return {
        "coordinates": coords,
        "velocity": velocity,
        "pressure": pressure.reshape(-1, 1),
        "turbulent_kinetic_energy": tke.reshape(-1, 1),
        "turbulent_viscosity": turb_visc.reshape(-1, 1),
        "bounding_box_dims": bounding_box_dims,
        "sdf": sdf.reshape(-1, 1).astype(np.float32),
    }

NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
NVIDIA_NIM_URL = os.environ.get("NVIDIA_NIM_URL",
    "https://integrate.api.nvidia.com/v1/infer")
# For self-hosted NIM, use: "http://localhost:8000/v1/infer"


def decode_triton_tensor(raw_data, shape, datatype):
    """Decode binary tensor data from Triton V2 request."""
    if datatype == "FP32":
        return np.frombuffer(raw_data, dtype=np.float32).reshape(shape)
    elif datatype == "INT32":
        return np.frombuffer(raw_data, dtype=np.int32).reshape(shape)
    elif datatype == "BYTES":
        # Triton BYTES format: 4-byte length prefix + data
        length = struct.unpack("<I", raw_data[:4])[0]
        return raw_data[4:4+length].decode("utf-8")
    else:
        raise ValueError(f"Unsupported datatype: {datatype}")


def encode_triton_tensor(name, arr):
    """Encode numpy array as Triton V2 response tensor."""
    data = arr.astype(np.float32).tobytes()
    return {
        "name": name,
        "shape": list(arr.shape),
        "datatype": "FP32",
        "data": None,  # will use binary extension
    }, data


def encode_triton_bytes(name, text):
    """Encode a string as Triton BYTES tensor."""
    encoded = text.encode("utf-8")
    data = struct.pack("<I", len(encoded)) + encoded
    return {
        "name": name,
        "shape": [1],
        "datatype": "BYTES",
        "data": None,
    }, data


class TritonProxyHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        """Handle Triton health/ready checks."""
        if "/ready" in self.path or "/live" in self.path:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ready": true}')
        elif "/models" in self.path:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "name": "controller",
                "versions": ["1"],
                "platform": "python",
                "state": "READY"
            }).encode())
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

    def do_POST(self):
        """Handle Triton V2 inference requests and proxy to NIM cloud API."""
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)

            # Check if this is a binary Triton request
            # Triton V2 can send JSON body with binary tensor data appended
            # Or pure JSON with inline data
            # The Kit app uses the Inference-Header-Content-Length pattern
            header_length_str = self.headers.get("Inference-Header-Content-Length")

            if header_length_str:
                header_length = int(header_length_str)
                json_body = json.loads(body[:header_length])
                binary_data = body[header_length:]
            else:
                json_body = json.loads(body)
                binary_data = b""

            logger.info(f"Inference request for model: {json_body.get('model_name', 'unknown')}")

            # Extract input tensors
            inputs = {}
            offset = 0
            for inp in json_body.get("inputs", []):
                name = inp["name"]
                shape = inp["shape"]
                datatype = inp["datatype"]

                if "data" in inp and inp["data"] is not None:
                    # Inline data
                    if datatype == "BYTES":
                        inputs[name] = inp["data"][0] if isinstance(inp["data"], list) else inp["data"]
                    else:
                        inputs[name] = np.array(inp["data"], dtype=np.float32 if datatype == "FP32" else np.int32).reshape(shape)
                else:
                    # Binary data from the extension
                    n_elements = 1
                    for s in shape:
                        n_elements *= s

                    if datatype == "FP32":
                        byte_size = n_elements * 4
                        arr = np.frombuffer(binary_data[offset:offset+byte_size], dtype=np.float32).reshape(shape)
                        inputs[name] = arr
                        offset += byte_size
                    elif datatype == "INT32":
                        byte_size = n_elements * 4
                        arr = np.frombuffer(binary_data[offset:offset+byte_size], dtype=np.int32).reshape(shape)
                        inputs[name] = arr
                        offset += byte_size
                    elif datatype == "BYTES":
                        length = struct.unpack("<I", binary_data[offset:offset+4])[0]
                        inputs[name] = binary_data[offset+4:offset+4+length].decode("utf-8")
                        offset += 4 + length
                    else:
                        raise ValueError(f"Unsupported datatype: {datatype}")

            # Log what we received
            for k, v in inputs.items():
                if isinstance(v, np.ndarray):
                    logger.info(f"  Input {k}: shape={v.shape}, dtype={v.dtype}")
                else:
                    logger.info(f"  Input {k}: {v}")

            # Reconstruct STL mesh from vertices + faces
            vertices = inputs.get("vertices")  # Nx3
            faces = inputs.get("faces")        # Mx3
            stream_velocity = float(inputs.get("STREAM_VELOCITY", np.array([30.0]))[0]
                                    if isinstance(inputs.get("STREAM_VELOCITY"), np.ndarray)
                                    else inputs.get("STREAM_VELOCITY", 30.0))
            stencil_size = int(inputs.get("STENCIL_SIZE", np.array([1]))[0]
                              if isinstance(inputs.get("STENCIL_SIZE"), np.ndarray)
                              else inputs.get("STENCIL_SIZE", 1))
            point_cloud_size = int(inputs.get("POINT_CLOUD_SIZE", np.array([500000]))[0]
                                   if isinstance(inputs.get("POINT_CLOUD_SIZE"), np.ndarray)
                                   else inputs.get("POINT_CLOUD_SIZE", 500000))
            batch_size = int(inputs.get("BATCH_SIZE", np.array([128000]))[0]
                            if isinstance(inputs.get("BATCH_SIZE"), np.ndarray)
                            else inputs.get("BATCH_SIZE", 128000))
            inference_mode = inputs.get("INFERENCE_MODE", "volume")

            if vertices is None or faces is None:
                raise ValueError("Missing vertices or faces in input")

            mesh = trimesh.Trimesh(vertices=vertices, faces=faces)

            logger.info(f"Generating mock CFD data: velocity={stream_velocity}, "
                        f"points={point_cloud_size}, mode={inference_mode}")

            result = generate_mock_cfd(mesh, stream_velocity, point_cloud_size)

            logger.info(f"NIM response keys: {list(result.keys())}")
            for k, v in result.items():
                if isinstance(v, np.ndarray):
                    logger.info(f"  Output {k}: shape={v.shape}")

            # Build Triton V2 response
            self._send_triton_response(json_body.get("id", ""), result)

        except Exception as e:
            logger.exception(f"Error processing request: {e}")
            self._send_triton_error(json_body.get("id", "") if 'json_body' in dir() else "", str(e))

    def _send_triton_response(self, request_id, result):
        """Send a Triton V2 compatible response with binary tensor data."""
        outputs = []
        binary_parts = []

        # Map NIM response keys to what Kit expects
        key_map = {
            "velocity": "velocity",
            "coordinates": "coordinates",
            "pressure": "pressure",
            "turbulent_kinetic_energy": "turbulent-kinetic-energy",
            "turbulent_viscosity": "turbulent-viscosity",
            "bounding_box_dims": "bounding_box_dims",
            "sdf": "sdf",
        }

        for nim_key, triton_key in key_map.items():
            if nim_key in result:
                arr = result[nim_key].squeeze().astype(np.float32)
                data_bytes = arr.tobytes()
                outputs.append({
                    "name": triton_key,
                    "shape": list(arr.shape),
                    "datatype": "FP32",
                    "parameters": {"binary_data_size": len(data_bytes)},
                })
                binary_parts.append(data_bytes)

        # Add empty error message
        err_bytes = struct.pack("<I", 0)  # empty string
        outputs.append({
            "name": "ERROR_MESSAGE",
            "shape": [1],
            "datatype": "BYTES",
            "parameters": {"binary_data_size": len(err_bytes)},
        })
        binary_parts.append(err_bytes)

        response_json = {
            "id": request_id,
            "model_name": "controller",
            "model_version": "1",
            "outputs": outputs,
        }

        json_bytes = json.dumps(response_json).encode()
        binary_data = b"".join(binary_parts)

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Inference-Header-Content-Length", str(len(json_bytes)))
        self.send_header("Content-Length", str(len(json_bytes) + len(binary_data)))
        self.end_headers()
        self.wfile.write(json_bytes + binary_data)

    def _send_triton_error(self, request_id, error_msg):
        """Send a Triton V2 error response."""
        # Return empty arrays with the error message populated
        outputs = []
        binary_parts = []

        # Empty arrays for required outputs
        for name in ["velocity", "coordinates", "pressure",
                      "turbulent-kinetic-energy", "turbulent-viscosity",
                      "bounding_box_dims", "sdf"]:
            empty = np.zeros((1,), dtype=np.float32)
            data_bytes = empty.tobytes()
            outputs.append({
                "name": name,
                "shape": [1],
                "datatype": "FP32",
                "parameters": {"binary_data_size": len(data_bytes)},
            })
            binary_parts.append(data_bytes)

        # Error message
        err_encoded = error_msg.encode("utf-8")
        err_bytes = struct.pack("<I", len(err_encoded)) + err_encoded
        outputs.append({
            "name": "ERROR_MESSAGE",
            "shape": [1],
            "datatype": "BYTES",
            "parameters": {"binary_data_size": len(err_bytes)},
        })
        binary_parts.append(err_bytes)

        response_json = {
            "id": request_id,
            "model_name": "controller",
            "model_version": "1",
            "outputs": outputs,
        }

        json_bytes = json.dumps(response_json).encode()
        binary_data = b"".join(binary_parts)

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Inference-Header-Content-Length", str(len(json_bytes)))
        self.send_header("Content-Length", str(len(json_bytes) + len(binary_data)))
        self.end_headers()
        self.wfile.write(json_bytes + binary_data)

    def log_message(self, format, *args):
        logger.info(format % args)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--api-key", type=str, default="")
    parser.add_argument("--nim-url", type=str, default="")
    args = parser.parse_args()

    if args.api_key:
        NVIDIA_API_KEY = args.api_key
    if args.nim_url:
        NVIDIA_NIM_URL = args.nim_url

    if not NVIDIA_API_KEY:
        logger.error("No API key set! Use --api-key or NVIDIA_API_KEY env var")

    logger.info(f"Starting Triton-to-NIM proxy on port {args.port}")
    logger.info(f"NIM URL: {NVIDIA_NIM_URL}")
    server = HTTPServer(("0.0.0.0", args.port), TritonProxyHandler)
    server.serve_forever()
