import { WikiDocument } from "@/components/wiki";
export default async function DocumentPage({ params }: { params: Promise<{ space: string; slug: string }> }) { const { space, slug } = await params; return <WikiDocument space={space} slug={slug} />; }
