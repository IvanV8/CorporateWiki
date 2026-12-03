import Link from "next/link";
import { Icon } from "./icon";

export function AdminPlanned({ title, description }: { title: string; description: string }) {
  return <><header className="page-header"><div><h1>{title}</h1><p className="intro">{description}</p></div></header><section className="panel planned-state"><Icon name="clock-3" size={28} aria-hidden="true" /><h2>Следующая фаза</h2><p>Раздел появится в фазе C, когда будут доступны соответствующие API.</p><Link className="button secondary" href="/admin/documents"><Icon name="arrow-left" size={16} aria-hidden="true" />Назад к документам</Link></section></>;
}
