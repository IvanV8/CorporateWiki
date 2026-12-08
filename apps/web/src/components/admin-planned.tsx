import Image from "next/image";
import Link from "next/link";
import { Icon } from "./icon";
import "./admin.css";

export function AdminPlanned({ title, description, showTrainingPreview = false }: {
  title: string;
  description: string;
  showTrainingPreview?: boolean;
}) {
  return <>
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        <p className="intro">{description}</p>
      </div>
    </header>
    <div className={showTrainingPreview ? "split admin-split" : undefined}>
      <section className="panel planned-state admin-planned-state">
        <Icon name="clock-3" size={24} className="admin-planned-icon" />
        <h2>Следующая фаза</h2>
        <p>Раздел появится в фазе C, когда будут доступны соответствующие API.</p>
        <Link className="button secondary" href="/admin/documents">
          <Icon name="arrow-left" size={16} />
          Назад к документам
        </Link>
      </section>
      {showTrainingPreview && <aside className="admin-rail">
        <section className="panel admin-training-preview">
          <h2>Динамика обучения</h2>
          <figure>
            <Image src="/design/loss-chart.svg" alt="Пример графика функции потерь по шагам обучения" width={344} height={194} />
            <figcaption className="meta">Пример графика</figcaption>
          </figure>
        </section>
      </aside>}
    </div>
  </>;
}
