import { useEffect } from "react";
import { useReactFlow, useViewportStore } from "@xyflow/react";

/** Keeps a map fitted when its pane resizes (a side panel opens) or its node set changes. */
export function FitOnResize({ watch, padding = "32px" }: { watch: string; padding?: `${number}px` }) {
  const { fitView } = useReactFlow();
  const width = useViewportStore((s) => s.width);
  const height = useViewportStore((s) => s.height);
  useEffect(() => {
    const id = requestAnimationFrame(() => void fitView({ padding, maxZoom: 1, duration: 0 }));
    return () => cancelAnimationFrame(id);
  }, [width, height, watch, fitView, padding]);
  return null;
}
