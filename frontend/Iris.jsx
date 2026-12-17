import { useEffect, useRef } from "preact/hooks";
export function Iris({ dark }) {
  const ref = useRef(null);
  useEffect(() => {
    const ctx = ref.current.getContext("2d");
    ctx.clearRect(0, 0, 1080, 310);
    ctx.strokeStyle = dark ? "#ffb56b" : "#ad4500";
    ctx.save();
    ctx.translate(540, 155);
    for (let i = -25; i <= 25; i++) {
      ctx.globalAlpha = 0.25 + 0.6 * Math.abs(i / 25);
      ctx.beginPath();
      for (let x = -530; x <= 530; x += 2) {
        const u = Math.abs(x);
        const y =
          i * 5.35 * Math.exp(-(u * u) / 42600) +
          Math.sin(u / 65 + i * 0.09) * 42 * Math.sin((Math.PI * u) / 530);
        ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    ctx.fillStyle = dark ? "#101113" : "#fff";
    ctx.beginPath();
    ctx.arc(0, 0, 99, 0, Math.PI * 2);
    ctx.fill();
    for (let i = 0; i < 222; i++) {
      ctx.rotate((Math.PI * 2) / 222);
      ctx.lineWidth = 1.8;
      ctx.globalAlpha = 0.5 + 0.5 * Math.cos(i * 13) ** 2;
      ctx.beginPath();
      ctx.moveTo(41 + 10 * Math.sin(i * 19) ** 2, 0);
      ctx.lineTo(79 + 17 * Math.cos(i * 7) ** 2, 0);
      ctx.stroke();
    }
    ctx.restore();
  }, [dark]);
  return (
    <canvas id="eye" ref={ref} width="1080" height="310" aria-hidden="true" />
  );
}
