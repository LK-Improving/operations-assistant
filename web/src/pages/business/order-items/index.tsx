import React from 'react';
import { ListOrdered } from 'lucide-react';
import { BusinessTablePage } from '../components/BusinessTablePage';

export default function OrderItemsManagementPage() {
  return <BusinessTablePage moduleKey="order_items" icon={ListOrdered} />;
}
