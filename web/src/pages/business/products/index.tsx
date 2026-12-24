import React from 'react';
import { Package } from 'lucide-react';
import { BusinessTablePage } from '../components/BusinessTablePage';

export default function ProductsManagementPage() {
  return <BusinessTablePage moduleKey="products" icon={Package} />;
}
