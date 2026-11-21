"use client";

import "@google/model-viewer";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { ArIcon, Spinner } from "@/components/Icons";
import { Notice } from "@/components/Notice";

type ModelViewerNode = HTMLElement & { canActivateAR?: boolean };

type Props = {
  src: string;
  alt: string;
  onArAvailable?: (available: boolean) => void; // after the model loads: can this device show AR?
};

/**
 * The Fit Box in 3D, and in AR at 1:1 scale on phones.
 * ar-scale="fixed" stops people from pinching it to the wrong size.
 * Quick Look (iOS) gets a USDZ that model-viewer generates from the GLB.
 * The "View in your room" button is model-viewer's AR slot: it only appears
 * where AR can start, so desktop browsers never see a dead button.
 */
export default function ModelViewerElement({ src, alt, onArAvailable }: Props) {
  const ref = useRef<ModelViewerNode>(null);
  const [status, setStatus] = useState<"loading" | "loaded" | "error">("loading");
  const [attempt, setAttempt] = useState(0);
  const reportAr = useEffectEvent((available: boolean) => onArAvailable?.(available));
  // Switching between the Fit Box and the 3D model loads a new file: show the spinner again.
  const [shownSrc, setShownSrc] = useState(src);
  if (shownSrc !== src) {
    setShownSrc(src);
    setStatus("loading");
  }

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const loaded = () => {
      setStatus("loaded");
      reportAr(Boolean(el.canActivateAR));
    };
    const failed = () => setStatus("error");
    el.addEventListener("load", loaded);
    el.addEventListener("error", failed);
    return () => {
      el.removeEventListener("load", loaded);
      el.removeEventListener("error", failed);
    };
  }, [src, attempt]);

  // model-viewer's own :host style sets height: 150px, which aspect-ratio can't
  // override, so the square comes from a wrapper and the viewer fills it.
  return (
    <div className="relative aspect-square w-full">
      <model-viewer
        key={`${src}#${attempt}`}
        ref={ref}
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
          className="absolute inset-x-4 bottom-4 flex items-center justify-center gap-2 rounded-xl bg-blue-600 px-4 py-4 text-lg font-semibold text-white shadow-lg active:bg-blue-700"
        >
          <ArIcon className="size-6" />
          View in your room
        </button>
      </model-viewer>

      {status === "loading" && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 text-sm text-neutral-500 dark:text-neutral-400">
          <Spinner className="size-5" />
          Loading the 3D view…
        </div>
      )}
      {status === "error" && (
        <div className="absolute inset-4 flex items-center">
          <Notice
            title="The 3D view didn't load"
            message="Check your connection and try again."
            onRetry={() => {
              setStatus("loading");
              setAttempt((n) => n + 1);
            }}
          />
        </div>
      )}
    </div>
  );
}
