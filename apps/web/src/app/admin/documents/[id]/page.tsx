import { AdminDocument } from "@/components/admin-documents";
export default async function Page({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<{ version?: string }> }) {
  const { id } = await params;
  const { version } = await searchParams;
  const selected = typeof version === "string" && /^[1-9]\d*$/.test(version) ? version : "";
  return <AdminDocument key={`${id}:${selected}`} id={id} initialVersion={selected} />;
}
