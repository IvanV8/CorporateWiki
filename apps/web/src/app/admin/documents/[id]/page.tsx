import { AdminDocument } from "@/components/admin-documents";
export default async function Page({ params }: { params: Promise<{ id: string }> }) { const { id } = await params; return <AdminDocument id={id} />; }
