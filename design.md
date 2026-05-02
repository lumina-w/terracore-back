# design.md — Guía de Diseño Técnico (Frontend)

## Principios UI/UX

- Claridad sobre densidad — cada pantalla expone solo lo necesario para operar
- Feedback inmediato en toda acción del usuario (loading, error, success)
- Mobile-first — el usuario opera desde campo, no desde escritorio
- Lenguaje en español, contextualizado al sector agropecuario colombiano

## Stack de Componentes

- UI base: `shadcn/ui` — no construir primitivos propios
- Estilos: Tailwind CSS utility-first — sin CSS custom salvo excepción justificada
- Iconografía: `lucide-react` — consistente con shadcn
- Tipografía y colores: definidos en `tailwind.config.ts` como tokens — no hardcodear valores

## Patrones de Componentes

```
src/components/
  ui/          # componentes shadcn (no modificar directamente)
  common/      # wrappers reutilizables (TableWrapper, PageHeader, AlertBadge)
  modules/     # componentes específicos por módulo (AnimalCard, StockAlert)
```

- Un componente = una responsabilidad
- Props tipadas siempre con TypeScript interfaces
- No pasar `tenant_id` como prop — viene del contexto de autenticación

## Consistencia Visual

- Estados de carga: `Skeleton` de shadcn — no spinners custom
- Formularios: `react-hook-form` + validación con `zod`
- Tablas: componente `DataTable` de shadcn con columnas tipadas
- Alertas de stock y vacunas: badge de color consistente (`destructive` = crítico, `warning` = próximo)

## Manejo de Estado y API

- Estado del servidor: `React Query` (`@tanstack/react-query`)
- Estado global de UI: `React Context` — solo para auth y tenant activo
- No usar Redux ni Zustand salvo instrucción explícita
- Llamadas a la API centralizadas en `src/api/<módulo>.ts`
- Errores HTTP manejados globalmente en el cliente axios — no en cada componente

## Estructura Frontend (Alto Nivel)

```
src/
  api/         # funciones de llamada a la API por módulo
  components/  # ui / common / modules
  context/     # AuthContext, TenantContext
  hooks/       # custom hooks (useAnimals, useInventory, etc.)
  pages/       # una carpeta por módulo
  types/       # interfaces TypeScript globales
  lib/         # utilidades, helpers, configuración de query client
```
