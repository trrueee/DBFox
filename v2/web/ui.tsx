import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import type { Cell } from "../src/types";

export function Dialog({title, close, children}: {title:string, close:()=>void, children:ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = ref.current!;
    node.showModal();
    return () => node.close();
  },[]);
  return <dialog ref={ref} onCancel={close} aria-label={title}>
    <header className="row"><h2>{title}</h2><button onClick={close} className="icon push" aria-label="关闭"><X/></button></header>
    {children}
  </dialog>;
}

export function Fox() {
  return <svg width="30" height="30" viewBox="0 0 36 36" fill="none" aria-hidden="true">
    <path d="M3 3 15 10H21L33 3 31 22 18 33 5 22Z" fill="#097669"/>
    <path d="M3 3 17 16 18 29 5 20Z" fill="#38bf98"/>
    <path d="M33 3 19 16 18 29 31 20Z" fill="#11a083"/>
    <path d="M7 16 15 20 13 22Z M29 16 21 20 23 22Z" fill="white"/>
    <path d="M15 27H21L18 30Z" fill="#003c3b"/>
  </svg>;
}

export function display(cell:Cell) {
  return cell === null ? <span className="null">NULL</span> : String(cell);
}
