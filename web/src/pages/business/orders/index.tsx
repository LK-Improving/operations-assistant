import React from 'react';
import { ShoppingBag } from 'lucide-react';
import { BusinessTablePage } from '../components/BusinessTablePage';

export default function OrdersManagementPage() {
  return <BusinessTablePage moduleKey="orders" icon={ShoppingBag} />;
}
