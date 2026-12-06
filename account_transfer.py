"""Однократный переезд профиля Ильи. Выполняется в транзакции при открытии SQLite."""

import json
import sqlite3

OLD_ID = 384144294
NEW_ID = 9134345618
TRANSFER_KEY = f"account_transfer:{OLD_ID}:{NEW_ID}"


def _merge(conn, table, fields, updates):
    """Ключ user_id меняется, остальные части ключа (чат, игра, слово…) сохраняются."""
    conn.execute(f"INSERT INTO {table} (user_id, {fields}) SELECT ?, {fields} FROM {table} "
                 f"WHERE user_id = ? ON CONFLICT DO {updates}", (NEW_ID, OLD_ID))
    conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (OLD_ID,))


def _move_relations(conn):
    for a, b, date in conn.execute("SELECT user1_id,user2_id,created_at FROM marriages "
                                   "WHERE user1_id=? OR user2_id=?", (OLD_ID, OLD_ID)).fetchall():
        partner = b if a == OLD_ID else a
        if partner != NEW_ID:
            conn.execute("INSERT INTO marriages VALUES (?,?,?) ON CONFLICT DO UPDATE SET "
                         "created_at=MIN(created_at,excluded.created_at)", (*sorted((partner, NEW_ID)), date))
    conn.execute("DELETE FROM marriages WHERE user1_id=? OR user2_id=?", (OLD_ID, OLD_ID))
    for table, left, right in (("marriage_proposals", "proposer_id", "target_id"), ("tajik_lobby", "target", "buyer")):
        for column in (left, right):
            conn.execute(f"UPDATE OR IGNORE {table} SET {column}=? WHERE {column}=?", (NEW_ID, OLD_ID))
            # Если после замены строка уже есть, это одна и та же пара.
            conn.execute(f"DELETE FROM {table} WHERE {column}=?", (OLD_ID,))
    conn.execute("DELETE FROM marriage_proposals WHERE proposer_id=? AND target_id=?", (NEW_ID, NEW_ID))


def _player_refs(value):
    if isinstance(value, list):
        return [_player_refs(item) for item in value]
    if isinstance(value, dict):
        if str(OLD_ID) in value and str(NEW_ID) in value:
            raise ValueError("Оба профиля присутствуют в состоянии одного игрового стола")
        return {(str(NEW_ID) if key == str(OLD_ID) else key): _player_refs(item) for key, item in value.items()}
    if value == OLD_ID:
        return NEW_ID
    return str(NEW_ID) if value == str(OLD_ID) else value


def _move_tables(conn):
    for row in conn.execute("SELECT id,chat_id,stake,seats,state,status FROM mp_tables WHERE seats LIKE ? OR state LIKE ?",
                            (f"%{OLD_ID}%", f"%{OLD_ID}%")).fetchall():
        seats = json.loads(row['seats'])
        ids = {seat['user_id'] for seat in seats}
        if {OLD_ID, NEW_ID} <= ids:
            # Оба места остаются в истории. Играть за двоих нельзя: как при multiplayer.cancel,
            # возвращаем каждому его входную ставку, включая оба взноса владельца.
            if row['status'] != 'done':
                for player in ids:
                    conn.execute('UPDATE wallets SET balance=balance+? WHERE chat_id=? AND user_id=?',
                                 (row['stake'], row['chat_id'], NEW_ID if player == OLD_ID else player))
                state = json.loads(row['state']) | {'over': {'text': 'Возврат ставок при переносе аккаунта', 'winners': []}}
                conn.execute("UPDATE mp_tables SET status='done',pot=0,turn_id=NULL,turn_until=NULL,state=? WHERE id=?",
                             (json.dumps(state, ensure_ascii=False), row['id']))
            continue
        conn.execute("UPDATE mp_tables SET seats=?,state=? WHERE id=?",
                     (json.dumps(_player_refs(seats), ensure_ascii=False),
                      json.dumps(_player_refs(json.loads(row['state'])), ensure_ascii=False), row['id']))
    for column in ('owner_id', 'turn_id'):
        conn.execute(f"UPDATE mp_tables SET {column}=? WHERE {column}=?", (NEW_ID, OLD_ID))


def _move_paid_games(conn):
    # За одним личным столом можно продолжить одну игру. При совпадении остаётся старая,
    # а ставка из второй возвращается в уже объединённый кошелёк.
    for table in ('blackjack_hands', 'mines_games'):
        rows = conn.execute(f'SELECT n.* FROM {table} n JOIN {table} o USING(chat_id) '
                            'WHERE n.user_id=? AND o.user_id=?', (NEW_ID, OLD_ID)).fetchall()
        for row in rows:
            if table == 'blackjack_hands':
                hand = json.loads(row['hand'])
                stake = hand['bet'] * (2 if hand['doubled'] else 1)
            else:
                stake = row['bet']
            conn.execute('UPDATE wallets SET balance=balance+? WHERE chat_id=? AND user_id=?', (stake, row['chat_id'], NEW_ID))
            conn.execute(f'DELETE FROM {table} WHERE chat_id=? AND user_id=?', (row['chat_id'], NEW_ID))
        conn.execute(f'UPDATE {table} SET user_id=? WHERE user_id=?', (NEW_ID, OLD_ID))

    # Если оба ставили на один рейс, оставляем две исторические строки. Возврат незакрытой
    # старой ставки должен прийти в новый кошелёк, а не при штатном возврате на старый ID.
    collisions = conn.execute('SELECT o.* FROM crash_bets o JOIN crash_bets n USING(chat_id,round) '
                              "WHERE o.user_id=? AND n.user_id=? AND o.status='open'", (OLD_ID, NEW_ID)).fetchall()
    for row in collisions:
        conn.execute('UPDATE wallets SET balance=balance+? WHERE chat_id=? AND user_id=?',
                     (row['amount'], row['chat_id'], NEW_ID))
        conn.execute("UPDATE crash_bets SET status='refunded',payout=amount WHERE chat_id=? AND round=? AND user_id=?",
                     (row['chat_id'], row['round'], OLD_ID))
    conn.execute('UPDATE OR IGNORE crash_bets SET user_id=? WHERE user_id=?', (NEW_ID, OLD_ID))


def transfer_owner(conn: sqlite3.Connection):
    if conn.execute("SELECT 1 FROM meta WHERE key=?", (TRANSFER_KEY,)).fetchone():
        return
    # Аккаунт Telegram и членство нового пользователя подтверждаются независимо от старого.
    conn.execute("INSERT OR IGNORE INTO users(user_id,full_name) SELECT ?,full_name FROM users WHERE user_id=?",
                 (NEW_ID, OLD_ID))
    conn.execute("INSERT OR IGNORE INTO chat_members(chat_id,user_id,is_member) "
                 "SELECT chat_id,?,0 FROM chat_members WHERE user_id=?", (NEW_ID, OLD_ID))
    conn.execute("DELETE FROM chat_members WHERE user_id=?", (OLD_ID,))
    conn.execute("DELETE FROM users WHERE user_id=?", (OLD_ID,))

    _merge(conn, 'nicknames', 'nickname', 'UPDATE SET nickname=excluded.nickname')
    _merge(conn, 'anketas', 'text', 'UPDATE SET text=excluded.text')
    _merge(conn, 'name_marks', 'badge,title', 'UPDATE SET badge=COALESCE(excluded.badge,badge),title=COALESCE(excluded.title,title)')
    _merge(conn, 'awaiting_anketa', 'chat_id', 'NOTHING')
    _merge(conn, 'member_since', 'chat_id,since', 'UPDATE SET since=MIN(since,excluded.since)')
    counts = 'message_count word_count stickers voices media questions caps'.split()
    additions = ','.join(f'{field}={field}+excluded.{field}' for field in counts)
    _merge(conn, 'message_stats', 'chat_id,created_at,updated_at,' + ','.join(counts),
           'UPDATE SET created_at=MIN(created_at,excluded.created_at),updated_at=MAX(updated_at,excluded.updated_at),' + additions)
    for table, key in [('word_stats', 'word'), ('hourly_stats', 'hour')]:
        _merge(conn, table, f'chat_id,{key},count', 'UPDATE SET count=count+excluded.count')
    _merge(conn, 'wallets', 'chat_id,balance,last_bonus,games,won,lost',
           'UPDATE SET balance=balance+excluded.balance,games=games+excluded.games,won=won+excluded.won,'
           "lost=lost+excluded.lost,last_bonus=NULLIF(MAX(COALESCE(last_bonus,''),COALESCE(excluded.last_bonus,'')),'')")
    _merge(conn, 'casino_stats', 'chat_id,game,plays,wagered,returned,best_win,special',
           'UPDATE SET plays=plays+excluded.plays,wagered=wagered+excluded.wagered,returned=returned+excluded.returned,'
           'best_win=MAX(best_win,excluded.best_win),special=special+excluded.special')
    _merge(conn, 'arcade_records', 'chat_id,game,score,made_at',
           'UPDATE SET score=excluded.score,made_at=excluded.made_at WHERE excluded.score>score '
           'OR (excluded.score=score AND excluded.made_at<made_at)')
    _merge(conn, 'counters', 'chat_id,key,value',
           "UPDATE SET value=CASE WHEN key IN ('walk:next','bum:fed_at') THEN MAX(value,excluded.value) ELSE value+excluded.value END")
    _merge(conn, 'achievements', 'chat_id,key,level,paid,updated_at',
           'UPDATE SET level=MAX(level,excluded.level),paid=paid+excluded.paid,updated_at=MAX(updated_at,excluded.updated_at)')
    _merge(conn, 'bums', 'chat_id,name,level,invested,earned,fed_until,collected_at',
           'UPDATE SET name=excluded.name,level=MAX(level,excluded.level),invested=invested+excluded.invested,'
           'earned=earned+excluded.earned,fed_until=MAX(fed_until,excluded.fed_until),'
           'collected_at=CASE WHEN excluded.level>=level THEN excluded.collected_at ELSE collected_at END')
    conn.execute('UPDATE bum_skins SET worn=0 WHERE user_id=? AND chat_id IN '
                 '(SELECT chat_id FROM bum_skins WHERE user_id=? AND worn=1)', (NEW_ID, OLD_ID))
    _merge(conn, 'bum_skins', 'chat_id,skin,got_at,worn', 'UPDATE SET got_at=MIN(got_at,excluded.got_at),worn=MAX(worn,excluded.worn)')
    _merge(conn, 'walks', 'chat_id,quest,node,steps,started_at',
           'UPDATE SET quest=excluded.quest,node=excluded.node,steps=excluded.steps,started_at=excluded.started_at '
           'WHERE excluded.started_at>=started_at')

    _move_paid_games(conn)
    for table in ('table_bets', 'shop_rains', 'tajik_of_day',
                  'bank_deposits', 'donations', 'phrases', 'quote_phrases', 'chat_log'):
        conn.execute(f'UPDATE {table} SET user_id=? WHERE user_id=?', (NEW_ID, OLD_ID))
    for table, column in [('shop_d20', 'buyer'), ('shop_d20', 'target'), ('jackpots', 'winner')]:
        conn.execute(f'UPDATE {table} SET {column}=? WHERE {column}=?', (NEW_ID, OLD_ID))
    for rain_id, caught in conn.execute('SELECT id,caught FROM shop_rains WHERE caught LIKE ?', (f'%{OLD_ID}%',)).fetchall():
        players = [str(NEW_ID) if uid == str(OLD_ID) else uid for uid in caught.split(',')]
        # Одна запись на уже выплаченную долю, даже если теперь две доли у одного владельца.
        conn.execute('UPDATE shop_rains SET caught=? WHERE id=?', (','.join(players), rain_id))
    _move_relations(conn)
    _move_tables(conn)
    for key, value in conn.execute("SELECT key,value FROM meta WHERE key LIKE ?", (f'anniversary:%:{OLD_ID}:%',)).fetchall():
        conn.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', (key.replace(f':{OLD_ID}:', f':{NEW_ID}:'), value))
        conn.execute('DELETE FROM meta WHERE key=?', (key,))
    conn.execute("INSERT INTO meta VALUES (?, 'done')", (TRANSFER_KEY,))
