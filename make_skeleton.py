"""Make an OpenPose skeleton from a photo — or from a pose you describe.

Runs on the model box (it needs controlnet_aux and torch):

    ./imagevenv/bin/python make_skeleton.py --image walk.jpg --out walk.png
    ./imagevenv/bin/python make_skeleton.py \
        --prompt "photograph of a man walking, mid stride, side view" \
        --seed 4 --out walk.png

The output is the 18-joint colour skeleton the pose control net expects: a
black background, one colour per limb, a dot on every joint. Feed it to
`/pose`-style generation, or open it in any paint app and drag a joint
somewhere else to make your own pose.
"""

import argparse

import torch
from PIL import Image


def generate_reference(prompt: str, seed: int, size: int = 512) -> Image.Image:
    """A photographic person to detect; the detector handles people, not art."""
    from diffusers import StableDiffusionPipeline

    pipe = StableDiffusionPipeline.from_pretrained(
        "Lykon/dreamshaper-8", torch_dtype=torch.float32, safety_checker=None,
        use_safetensors=True).to("cuda")
    pipe.set_progress_bar_config(disable=True)
    image = pipe(prompt=prompt,
                 negative_prompt="extra people, cropped, blurry, text",
                 num_inference_steps=25, guidance_scale=7.5, width=size,
                 height=size,
                 generator=torch.Generator(device="cuda").manual_seed(seed)
                 ).images[0]
    del pipe
    torch.cuda.empty_cache()
    return image


def detect_skeleton(image: Image.Image, size: int = 512,
                    keypoints_out: str = "") -> Image.Image:
    """Draw the skeleton, and optionally save the raw joints as JSON."""
    import json

    from controlnet_aux import OpenposeDetector

    detector = OpenposeDetector.from_pretrained("lllyasviel/Annotators")
    detector.to("cuda")
    resized = image.convert("RGB").resize((size, size))
    skeleton = detector(resized, detect_resolution=size, image_resolution=size,
                        include_hand=False, include_face=False)
    if keypoints_out:
        import numpy as np

        # detect_poses wants a BGR array, not a PIL image.
        array = np.array(resized)[:, :, ::-1].copy()
        poses = detector.detect_poses(array, include_hand=False,
                                      include_face=False)
        if not poses:
            raise RuntimeError("no person found in that picture")
        # detect_poses hands back 0..1 coordinates and None for a joint it
        # could not see; store pixels so the number matches --size.
        joints = [None if keypoint is None else
                  [float(keypoint.x) * size, float(keypoint.y) * size]
                  for keypoint in poses[0].body.keypoints]
        with open(keypoints_out, "w", encoding="utf-8") as handle:
            json.dump({"size": size, "keypoints": joints}, handle)
        print("wrote", keypoints_out, f"({len(joints)} joints)")
    return skeleton


def main() -> None:
    parser = argparse.ArgumentParser(description="Photo (or a prompt) to pose skeleton")
    parser.add_argument("--image", help="photo of a person in the pose you want")
    parser.add_argument("--prompt", help="instead of --image, render a reference first")
    parser.add_argument("--seed", type=int, default=4)
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--out", default="skeleton.png")
    parser.add_argument("--json", default="", dest="keypoints_out",
                        help="save the raw joints too, for building a cycle")
    parser.add_argument("--keep-reference", help="save the reference image too")
    args = parser.parse_args()

    if not args.image and not args.prompt:
        parser.error("give --image or --prompt")

    if args.image:
        source = Image.open(args.image).convert("RGB")
    else:
        source = generate_reference(args.prompt, args.seed, args.size)
        if args.keep_reference:
            source.save(args.keep_reference)

    skeleton = detect_skeleton(source, args.size, args.keypoints_out)
    skeleton.save(args.out)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
