"""Create sample local data for a model, to test data-source = "local" (FEDSBC_ENV=prod).

Takes a random slice of Fashion-MNIST and saves it in the platform format:
    <models-dir>/<model>/data/sample.npz   with arrays x (N, 28, 28) uint8 and y (N,)

Run it on the device with the Flower environment (it has TensorFlow):
    sudo -u fedsbc KERAS_HOME=/opt/fedsbc/var/keras \
      /opt/fedsbc/frameworks/flower/.venv/bin/python deploy/tools/make_sample_data.py --samples 5000

It is only a test tool: in production the data comes from the device itself.
"""

import argparse
import os
import zlib

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models-dir", default=os.environ.get("MODELS_DIR", "/opt/fedsbc/models"))
    parser.add_argument("--model", default="fashion-cnn")
    parser.add_argument("--samples", type=int, default=5000)
    parser.add_argument("--device-id", default=os.uname().nodename,
                        help="used as random seed, so each device gets different data")
    args = parser.parse_args()

    import tensorflow as tf

    (x, y), _ = tf.keras.datasets.fashion_mnist.load_data()
    rng = np.random.default_rng(zlib.crc32(args.device_id.encode()))
    idx = rng.choice(len(x), size=min(args.samples, len(x)), replace=False)

    folder = os.path.join(args.models_dir, args.model, "data")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "sample.npz")
    np.savez_compressed(path, x=x[idx], y=y[idx].astype("int64"))
    print(f"guardado {path}: {len(idx)} ejemplos, clases {sorted(set(y[idx].tolist()))}")


if __name__ == "__main__":
    main()
