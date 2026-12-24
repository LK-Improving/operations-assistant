import React from 'react';
import { RotateCcw } from 'lucide-react';
import { BusinessTablePage } from '../components/BusinessTablePage';

export default function RefundsManagementPage() {
  return <BusinessTablePage moduleKey="refunds" icon={RotateCcw} />;
}
