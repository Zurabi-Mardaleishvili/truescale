"use client";

import dynamic from "next/dynamic";

// <model-viewer> touches window and customElements when its module loads,
// so it only ever loads in the browser.
const ModelViewerElement = dynamic(() => import("@/components/ModelViewerElement"), {
  ssr: false,
  loading: () => <ViewerPlaceholder />,
});

function ViewerPlaceholder() {
  return <div className="aspect-square w-full animate-pulse rounded-2xl bg-neutral-100 dark:bg-neutral-800" />;
}

export function ModelViewer(props: { src: string; alt: string; onArAvailable?: (available: boolean) => void }) {
  return <ModelViewerElement {...props} />;
}
