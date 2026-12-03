import Link from "next/link";
import { ArrowLeft, Clock3 } from "lucide-react";

export function AdminPlanned({ title, description }: { title: string; description: string }) {
  return <><header className="page-header"><div><h1>{title}</h1><p className="intro">{description}</p></div></header><section className="panel planned-state"><Clock3 size={28} aria-hidden="true" /><h2>Следующая фаза</h2><p>Раздел появится в фазе C, когда будут доступны соответствующие API.</p><Link className="button secondary" href="/admin/documents"><ArrowLeft size={16} aria-hidden="true" />Назад к документам</Link></section></>;
}
