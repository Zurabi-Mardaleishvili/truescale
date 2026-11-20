"use client";

import { QRCodeSVG } from "qrcode.react";
import { useSyncExternalStore } from "react";

const noSubscribe = () => () => {};

/** A QR code of this page, so desktop visitors can open it on their phone for AR. */
export function PageQrCode() {
  const url = useSyncExternalStore(noSubscribe, () => window.location.href, () => null);
  if (!url) return null;
  return (
    <div className="flex items-center gap-4 rounded-2xl border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
      <div className="shrink-0 rounded-lg bg-white p-2">
        <QRCodeSVG value={url} size={128} marginSize={0} title="Open this page on your phone" />
      </div>
      <div className="text-sm">
        <p className="font-semibold">See it in your room</p>
        <p className="mt-1 text-neutral-600 dark:text-neutral-400">
          Scan this with your phone&apos;s camera, then tap <span className="font-medium">View in your room</span>.
        </p>
      </div>
    </div>
  );
}
