# Carga experimental: servicio de inferencia (`fedsbc-inference`)

**Solo para los experimentos de la tesis. No es parte de la plataforma**: en producción
cada equipo tiene su propia carga real y esto no se instala. No usa el `.env`.

En el borde el aprendizaje federado corre en segundo plano mientras el equipo atiende
su aplicación. Este servicio hace de esa aplicación en los equipos de prueba: ejecuta
el modelo HAR (TFLite, LiteRT, ~75 MB) con una demanda que cambia en el tiempo:

- **base:** 25 % de la CPU total, continuo (el estado normal que aprende la línea base);
- **picos:** 80 % durante 2–5 min cada 15–20 min, el primero 8–13 min después del inicio
  del ciclo. Ciclo de 60 min alineado al reloj UTC: los mismos picos en cada ciclo; cada
  equipo tiene sus horarios (semilla + ID del equipo).

Su estado por segundo (`/opt/fedsbc/var/workload/state.json`) lo publica el agente como
métrica `workload`: es la verdad de referencia. La fórmula de salud no lo usa.

## Configuración

`profile.json` (versionado: cada corrida queda ligada a una configuración exacta).

| Clave | Qué es |
|---|---|
| `profile` | `cycle` (base + picos), `steps` (dosis-respuesta), `fixed`, `off` |
| `cycle_min`, `base_pct`, `peak_pct`, `seed` | ciclo, demanda base y de pico (% de la CPU total), semilla |
| `first_peak_min`, `peak_every_min`, `peak_len_min` | horario de los picos |
| `peak_mem_mb` | memoria extra durante un pico (cola de pedidos) |
| `steps`, `step_min` | niveles y duración de cada uno (perfil `steps`) |
| `fixed_pct` | demanda del perfil `fixed` |
| `model_path` | modelo a servir; vacío = el desplegado por el model-manager o el de `bootstrap/` |
| `limits` | límites de systemd (`CPUQuota`, `MemoryMax`) |

Cambiar el experimento para todos: editar `profile.json`, commit y reinstalar en cada
equipo. Cambio puntual en un equipo: opciones del instalador.

## Uso (en el equipo, después de `deploy/install.sh`)

    sudo python3 experiments/workload/install.py                  # perfil del repo
    sudo python3 experiments/workload/install.py --profile steps  # dosis-respuesta
    sudo python3 experiments/workload/install.py --profile fixed --fixed-pct 40
    sudo python3 experiments/workload/install.py --profile off    # sin carga
    sudo python3 experiments/workload/install.py --remove         # retirar todo

    journalctl -u fedsbc-inference -f
    cat /opt/fedsbc/var/workload/state.json
    timedatectl | grep synchronized          # los ciclos dependen del reloj (NTP)

Pruebas: `python3 -m pytest experiments/workload`.
