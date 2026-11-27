#pragma once
#include <gum/gum.h>

typedef struct _EngineModules EngineModules;
EngineModules *engine_modules_new(void);
void engine_modules_free(EngineModules *self);
gchar *engine_modules_list(EngineModules *self, const gchar *name, guint offset, guint limit, gchar **error);
gchar *engine_modules_bind(EngineModules *self, const gchar *instance, gchar **error);
gchar *engine_modules_resolve(EngineModules *self, guint binding, const gchar *symbol, gchar **error);
gboolean engine_modules_release(EngineModules *self, guint binding, gchar **error);
EngineModules *engine_modules_hold(EngineModules *self, guint binding, gchar **error);
