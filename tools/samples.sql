create database d; use d;
create table t (id int primary key, s varchar(50));
insert into t values (1,'one'),(2,'multi
line	tab');
prepare p from 'select s from t where id = ?'; set @i = 1; execute p using @i; deallocate prepare p;
select s
  from t

 where id = 2;
select /* 100 characters and more */ 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
