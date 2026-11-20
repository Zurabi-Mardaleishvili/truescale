"use client";

import "@google/model-viewer";

/**
 * The Fit Box in 3D, and in AR at 1:1 scale on phones.
 * ar-scale="fixed" stops people from pinching it to the wrong size.
 * Quick Look (iOS) gets a USDZ that model-viewer generates from the GLB.
 */
export default function ModelViewerElement({ src, alt }: { src: string; alt: string }) {
  // model-viewer's own :host style sets height: 150px, which aspect-ratio can't
  // override, so the square comes from a wrapper and the viewer fills it.
  return (
    <div className="aspect-square w-full">
      <model-viewer
        src={src}
        alt={alt}
        ar
        ar-modes="webxr scene-viewer quick-look"
        ar-scale="fixed"
        ar-placement="floor"
        camera-controls
        touch-action="pan-y"
        shadow-intensity="1"
        camera-orbit="35deg 70deg auto"
        className="block h-full w-full rounded-2xl bg-linear-to-b from-neutral-100 to-neutral-200 dark:from-neutral-800 dark:to-neutral-900"
      >
        <button
          slot="ar-button"
          type="button"
          className="absolute inset-x-4 bottom-4 rounded-xl bg-blue-600 px-4 py-3.5 text-base font-semibold text-white shadow-lg"
        >
          View in your room
        </button>
      </model-viewer>
    </div>
  );
}
