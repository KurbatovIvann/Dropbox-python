import type { ReactNode } from "react";

interface SheetProps {
  /** Where the sheet stands and how far it leans. */
  transform: string;
  width: number;
  height: number;
  className: string;
  children: ReactNode;
}

/** One sheet with a folded corner; `children` is what is drawn on it, in white. */
function Sheet({ transform, width, height, className, children }: SheetProps) {
  const fold = width - 70;
  return (
    <g transform={transform}>
      <path d={`M0 0h${String(fold)}l70 70v${String(height)}H0z`} className={className} />
      <path d={`M${String(fold)} 0l70 70h-70z`} fill="#fff" fillOpacity={0.6} />
      {children}
    </g>
  );
}

/** Files of every kind rising from a folder. Decoration only. */
export function Poster({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 800 620"
      preserveAspectRatio="xMidYMin slice"
      className={className}
      fill="none"
      stroke="#fff"
      strokeWidth={0}
    >
      <Sheet
        transform="translate(60 150) rotate(-12)"
        width={262}
        height={460}
        className="fill-kind-sheet"
      >
        <path
          d="M36 110h190v170H36zM36 166h190M36 223h190M99 110v170M162 110v170"
          strokeWidth={10}
        />
      </Sheet>
      <Sheet
        transform="translate(500 96) rotate(11)"
        width={280}
        height={480}
        className="fill-kind-audio"
      >
        <path
          d="M40 190v50M80 150v130M120 175v80M160 130v170M200 165v100M240 195v40"
          strokeWidth={16}
          strokeLinecap="round"
        />
      </Sheet>
      <Sheet
        transform="translate(210 40) rotate(-4)"
        width={270}
        height={520}
        className="fill-kind-document"
      >
        <path d="M40 110h180M40 150h210M40 190h150M40 230h200" strokeWidth={14} />
      </Sheet>
      <Sheet
        transform="translate(372 120) rotate(6)"
        width={300}
        height={500}
        className="fill-kind-image"
      >
        <circle cx="205" cy="120" r="24" fill="#fff" />
        <path d="M0 330l95-130 62 74 44-48 99 104v150H0z" fill="#fff" fillOpacity={0.9} />
      </Sheet>
      <path d="M-20 400a34 34 0 0 1 34-34h230l66 62h520v220H-20z" fill="#b87e06" />
      <path d="M-20 470h840v170H-20z" fill="#e3a21a" />
    </svg>
  );
}
