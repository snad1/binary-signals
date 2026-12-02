import type { Metadata } from "next";

import { EnrolForm } from "@/components/auth/EnrolForm";

export const metadata: Metadata = { title: "Set up two-factor sign-in" };

export default function EnrolPage() {
  return <EnrolForm />;
}
